"""Helpers shared by the application renderers (macon/apps/<type>.py).

Every renderer module exposes the same interface (docs/scenario.md, sections 2-4):
  build(tag=..., scenario=None)           images of the plug-in (macon/images.py: local build +
                                          k3d image import, or nothing with images.source registry)
  render(app, scenario) -> [yaml docs]    Namespace, ConfigMaps, Deployments, Services
  agent_conf(app, scenario) -> dict       app.conf of the domain agent (agent/app-onco.conf format)
  metrics_conf(app, scenario) -> dict     metrics.conf of the agent (agent/metrics-onco-a.conf format)
  load_job(app, scenario, seed, run_id) -> [yaml docs]   the load of one run
  load_duration_s(app, scenario, seed) -> int            how long that load lasts

`app` and `scenario` are the resolved dicts of macon/scenario.py. Everything
here is pure except build() and run().
"""
import importlib.util
import json
import math
from pathlib import Path

import yaml

from macon import paths, proc

REPO = paths.REPO   # the checkout root; kept for compatibility: use macon.paths
CLUSTER = "continuum"
TIERS = ("edge", "fog", "cloud")
K6_IMAGE = "grafana/k6@sha256:3d8e5c7f1d53ec59408c2ffbd9943602a0985ffcbd4a2430ec00f3ffca89796e"  # k6 v2.4.0
OTEL_EXPORT_MS = "5000"


class RenderError(ValueError):
    """The app cannot be rendered for this scenario: the message says why."""


# --- YAML -------------------------------------------------------------------------
class _Dumper(yaml.SafeDumper):
    """Multi-line strings (ConfigMap files) as literal blocks."""


def _str(dumper, value):
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _str)


def dump(obj):
    return yaml.dump(obj, Dumper=_Dumper, sort_keys=False, default_flow_style=False, width=1000)


def docs(*objs):
    return [dump(o) for o in objs]


# --- placement --------------------------------------------------------------------
def domain_nodes(scenario, domain, tier):
    """Nodes of `domain` with `tier`, in scenario order (edge-1 before edge-2)."""
    members = set(scenario["domains"][domain]["nodes"])
    return [n["name"] for n in scenario["nodes"] if n["name"] in members and n["tier"] == tier]


def node_tier(scenario, name):
    for n in scenario["nodes"]:
        if n["name"] == name:
            return n["tier"]
    raise RenderError(f"unknown node '{name}' (nodes: {', '.join(n['name'] for n in scenario['nodes'])})")


def place(scenario, domain, tier=None, node=None, where="component"):
    """Initial node: `node` if given; else the first node of `tier` in the domain
    (edge, fog) or the first cloud. An edge-less domain puts edge components on its fog."""
    if node:
        node_tier(scenario, node)
        return node
    if tier not in TIERS:
        raise RenderError(f"{where}: tier must be one of {', '.join(TIERS)} (got '{tier}')")
    if tier == "cloud":
        if not scenario["clouds"]:
            raise RenderError(f"{where}: tier cloud, but the scenario has no cloud node")
        return scenario["clouds"][0]
    found = domain_nodes(scenario, domain, tier)
    if not found and tier == "edge":
        found = domain_nodes(scenario, domain, "fog")
    if not found:
        raise RenderError(f"{where}: domain '{domain}' has no {tier} node")
    return found[0]


# --- Kubernetes objects -----------------------------------------------------------
def labels(app, component):
    return {"app": app["name"], "component": component, "domain": app["domain"]}


def selector(app, component):
    return {"app": app["name"], "component": component}


def selector_str(app, component):
    return f"app={app['name']},component={component}"


def namespace(app):
    return {"apiVersion": "v1", "kind": "Namespace",
            "metadata": {"name": app["namespace"], "labels": {"app": app["name"], "domain": app["domain"]}}}


def otel_env(app, service_name, component=None):
    """Downward API + OTLP to the node's OTel agent (status.hostIP:4317), like qos-app.
    Resource attributes app, domain (and component, when given) become Prometheus labels."""
    attrs = f"k8s.node.name=$(K8S_NODE_NAME),app={app['name']},domain={app['domain']}"
    if component:
        attrs += f",component={component}"
    return [
        {"name": "K8S_NODE_NAME", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}},
        {"name": "K8S_NODE_IP", "valueFrom": {"fieldRef": {"fieldPath": "status.hostIP"}}},
        {"name": "OTEL_SERVICE_NAME", "value": service_name},
        {"name": "OTEL_RESOURCE_ATTRIBUTES", "value": attrs},
        {"name": "OTEL_EXPORTER_OTLP_ENDPOINT", "value": "http://$(K8S_NODE_IP):4317"},
        {"name": "OTEL_METRIC_EXPORT_INTERVAL", "value": OTEL_EXPORT_MS},
    ]


def env_list(values):
    return [{"name": k, "value": str(v)} for k, v in values.items()]


def deployment(app, name, component, node, container, recreate=False, volumes=None, grace_s=None):
    """One replica, pinned with nodeSelector continuum/name=<node>, no CPU limits."""
    pod = {"nodeSelector": {"continuum/name": node}, "containers": [container]}
    if grace_s is not None:
        pod["terminationGracePeriodSeconds"] = grace_s
    if volumes:
        pod["volumes"] = volumes
    spec = {"replicas": 1, "selector": {"matchLabels": selector(app, component)}}
    if recreate:
        spec["strategy"] = {"type": "Recreate"}
    spec["template"] = {"metadata": {"labels": labels(app, component)}, "spec": pod}
    return {"apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": name, "namespace": app["namespace"], "labels": labels(app, component)},
            "spec": spec}


def service(app, name, component, port):
    return {"apiVersion": "v1", "kind": "Service",
            "metadata": {"name": name, "namespace": app["namespace"], "labels": labels(app, component)},
            "spec": {"selector": selector(app, component), "ports": [{"port": port, "targetPort": port}]}}


def configmap(app, name, data, component=None):
    meta = {"name": name, "namespace": app["namespace"],
            "labels": labels(app, component) if component else {"app": app["name"], "domain": app["domain"]}}
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta, "data": data}


# --- agent metrics ------------------------------------------------------------------
def node_metrics():
    """Node entries every domain agent needs (as in agent/metrics-onco-a.conf)."""
    return {
        "node_cpu_cores": {"query": "k8s_node_cpu_utilization_ratio", "type": "per_node",
                           "node_label": "continuum_node"},
        "link_rtt_ms": {"query": "histogram_quantile(0.5, sum by (le, continuum_node, peer_node) "
                                 "(rate(netprobe_rtt_seconds_bucket[1m]))) * 1000",
                        "type": "per_node", "node_label": ["continuum_node", "peer_node"]},
    }


def pod_regex(deployment_name):
    """Pods of one Deployment: <deployment>-<replicaset hash>-<suffix> (not <deployment>-x-...)."""
    return f"{deployment_name}-[a-z0-9]+-[a-z0-9]+"


def own_cpu_query(app, deployment_name):
    return (f'sum(k8s_pod_cpu_utilization_ratio{{k8s_namespace_name="{app["namespace"]}",'
            f'k8s_pod_name=~"{pod_regex(deployment_name)}"}})')


def offered_peak_query(app, component):
    """Peak over 5 min of the component's offered cores (docs/scenario.md, section 2)."""
    return (f'max_over_time(sum(app_offered_cores{{app="{app["name"]}",component="{component}"}})'
            f'[5m:15s])')


def qos_query(app):
    # avg: qos-app exports one series per worker process; the others export one
    return f'avg(app_qos{{app="{app["name"]}"}})'


# --- load ---------------------------------------------------------------------------
def _schedule_module():
    path = paths.resource("scripts", "loadgen-schedule.py")
    spec = importlib.util.spec_from_file_location("loadgen_schedule", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_seed(app, seed):
    """The run's seed when given, else the app's own load seed."""
    return int(app["load"]["seed"] if seed is None else seed)


def schedule(app, seed, scale=None):
    """Arrival schedule (scripts/loadgen-schedule.py) of the app's load profile.
    With scale != 1 the rates are multiplied and expressed per minute (k6 timeUnit
    1m), so fractional rates survive; peak_rate stays in req/s (VU sizing)."""
    load = app["load"]
    path = paths.find(f"loadgen/profiles/{load['profile']}.json")
    with open(path, encoding="utf-8") as f:
        profile = json.load(f)
    profile["name"] = load["profile"]
    sched = _schedule_module().build(profile, load_seed(app, seed))
    scale = float(load.get("scale", 1.0) if scale is None else scale)
    if scale != 1.0:
        sched["scale"] = scale
        sched["time_unit"] = "1m"
        sched["start_rate"] = int(round(sched["start_rate"] * scale * 60))
        sched["stages"] = [{"target": int(round(s["target"] * scale * 60)), "duration": s["duration"]}
                           for s in sched["stages"]]
        sched["peak_rate"] = int(math.ceil(sched["peak_rate"] * scale))
    return sched


def k6_job(app, target_url, sched, run_id, extra_env=None):
    """ConfigMap (loadgen/load.js + schedule) and the k6 Job on the control plane,
    as scripts/load-run.sh does, in the app's namespace. `extra_env` ({name: value})
    adds load.js options (METHOD, BODY, CONTENT_TYPE, SEND_CPU_MS)."""
    with open(paths.resource("loadgen", "load.js"), encoding="utf-8") as f:
        script = f.read()
    cm = configmap(app, "k6-load", {"load.js": script, "schedule.json": json.dumps(sched, indent=1)}, "load")
    meta = {"name": "k6-load", "namespace": app["namespace"], "labels": labels(app, "load")}
    if run_id:
        meta["annotations"] = {"macon/run-id": str(run_id)}
    job = {"apiVersion": "batch/v1", "kind": "Job", "metadata": meta, "spec": {
        "backoffLimit": 0,
        "ttlSecondsAfterFinished": 3600,
        "template": {"metadata": {"labels": labels(app, "load")}, "spec": {
            "restartPolicy": "Never",
            "nodeSelector": {"node-role.kubernetes.io/control-plane": "true"},
            "tolerations": [{"key": "node-role.kubernetes.io/control-plane", "operator": "Exists",
                             "effect": "NoSchedule"}],
            "containers": [{"name": "k6", "image": K6_IMAGE,
                            "args": ["run", "--quiet", "/scripts/load.js"],
                            "env": [{"name": "TARGET_URL", "value": target_url}]
                                   + env_list(extra_env or {}),
                            "volumeMounts": [{"name": "scripts", "mountPath": "/scripts"}]}],
            "volumes": [{"name": "scripts", "configMap": {"name": "k6-load"}}]}}}}
    return docs(cm, job)


# --- side effects ---------------------------------------------------------------------
def run(cmd):
    proc.run(cmd)                 # quiet unless `macon -v` (macon/proc.py)


def build_image(context, tag, cluster=CLUSTER, dockerfile=None):
    """docker build, then k3d image import (the tag does not change on rebuilds:
    running Deployments need a rollout restart to pick the new image).
    The commands come from macon/images.py (the one place that knows the sources)."""
    from macon import images
    images.build_local(tag, context, cluster, dockerfile, runner=lambda cmd: run(cmd))
