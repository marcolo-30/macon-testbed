"""Renderer of `type: ubench` apps: a microservice graph (apps/ubench, README.md there).

One Deployment + Service per service of the graph (`app["spec"]`, a YAML file
relative to the repo), all from the image ubench:dev; the graph, with the
scenario's qos block, is mounted from a ConfigMap. Initial placement: `node:` or
`tier:` of the service; else the entry service on the domain's first edge and the
others on the domain's first fog.

params (all optional): image (default ubench:dev).
"""
import re
from pathlib import Path

import yaml

from macon import images, paths
from macon.apps import common
from macon.apps.common import RenderError

IMAGE = "ubench:dev"
CONTEXT = "apps/ubench"
PORT = 8080
JOB_KEYS = {"cpu": ("ms",), "memory": ("mib",), "io": ("kib",), "sleep": ("ms",)}
SERVICE_KEYS = {"job", "calls", "mode", "response_kib", "state_mib", "restore_ms_per_mib", "migrable",
                "tiers", "tier", "node", "workers", "timeout_s", "priority"}
NAME_RE = re.compile(r"^[a-z]([a-z0-9-]{0,40}[a-z0-9])?$")


def build(tag=IMAGE, cluster=common.CLUSTER, scenario=None):
    """Local source: build + import (macon/images.py); registry: nothing to build."""
    if scenario is not None:
        return images.ensure(scenario, ["ubench"])
    common.build_image(CONTEXT, tag, cluster)


# --- graph ------------------------------------------------------------------------------
def load_graph(spec_path, repo=None):
    if not spec_path:
        raise RenderError("ubench app needs `spec`: a service graph such as apps/ubench/examples/chain-3.yaml")
    path = Path(spec_path)
    path = path if path.is_absolute() else (Path(repo) / path if repo is not None else paths.find(path))
    try:
        with open(path, encoding="utf-8") as f:
            graph = yaml.safe_load(f)
    except OSError as e:
        raise RenderError(f"cannot read ubench graph {spec_path}: {e.strerror}") from None
    return validate_graph(graph, str(spec_path))


def jobs_of(svc):
    jobs = svc.get("job") or []
    return [jobs] if isinstance(jobs, dict) else list(jobs)


def validate_graph(graph, where="graph"):
    """Check a service graph and return it with `defaults` merged into every service
    and `entry` set. Raises RenderError."""
    if not isinstance(graph, dict) or not isinstance(graph.get("services"), dict) or not graph["services"]:
        raise RenderError(f"{where}: expected a mapping with a non-empty `services` mapping")
    defaults = graph.get("defaults") or {}
    services = {}
    for name, svc in graph["services"].items():
        w = f"{where}: service {name}"
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise RenderError(f"{w}: name must match {NAME_RE.pattern} (a DNS label)")
        svc = {**defaults, **(svc or {})}
        unknown = set(svc) - SERVICE_KEYS
        if unknown:
            raise RenderError(f"{w}: unknown keys {sorted(unknown)}")
        for job in jobs_of(svc):
            kind = job.get("type") if isinstance(job, dict) else None
            if kind not in JOB_KEYS:
                raise RenderError(f"{w}: job type must be one of {', '.join(JOB_KEYS)}")
            for k in JOB_KEYS[kind]:
                if not isinstance(job.get(k), (int, float)) or job[k] < 0:
                    raise RenderError(f"{w}: {kind} job needs a number {k} >= 0")
        if svc.get("mode", "sequential") not in ("sequential", "parallel"):
            raise RenderError(f"{w}: mode must be sequential or parallel")
        if not isinstance(svc.get("calls", []), list):
            raise RenderError(f"{w}: calls must be a list of service names")
        if not isinstance(svc.get("migrable", False), bool):
            raise RenderError(f"{w}: migrable must be true or false")
        for t in svc.get("tiers") or []:
            if t not in common.TIERS:
                raise RenderError(f"{w}: tiers must be in {', '.join(common.TIERS)}")
        if "tier" in svc and svc["tier"] not in common.TIERS:
            raise RenderError(f"{w}: tier must be one of {', '.join(common.TIERS)}")
        for k in ("state_mib", "restore_ms_per_mib", "response_kib", "timeout_s"):
            if k in svc and (not isinstance(svc[k], (int, float)) or svc[k] < 0):
                raise RenderError(f"{w}: {k} must be a number >= 0")
        services[name] = svc
    for name, svc in services.items():
        for c in svc.get("calls") or []:
            if c not in services:
                raise RenderError(f"{where}: service {name} calls unknown service '{c}'")
    entry = graph.get("entry", next(iter(services)))
    if entry not in services:
        raise RenderError(f"{where}: entry '{entry}' is not a service")
    # no cycles (a request would never end)
    state = {}

    def visit(n, path):
        if state.get(n) == "open":
            raise RenderError(f"{where}: call cycle {' -> '.join(path + [n])}")
        if state.get(n) == "done":
            return
        state[n] = "open"
        for c in services[n].get("calls") or []:
            visit(c, path + [n])
        state[n] = "done"
    visit(entry, [])
    unreachable = [n for n in services if n not in state]
    if unreachable:
        raise RenderError(f"{where}: services not reachable from the entry: {', '.join(unreachable)}")
    out = {k: v for k, v in graph.items() if k not in ("services", "defaults")}
    out.update({"entry": entry, "services": services})
    return out


def peers(graph, name):
    """Services a service talks to: its callers and its callees."""
    callers = [n for n, s in graph["services"].items() if name in (s.get("calls") or [])]
    callees = list(graph["services"][name].get("calls") or [])
    return sorted(set(callers + callees))


def placement(app, scenario, graph=None):
    """{service: initial node}."""
    graph = graph or load_graph(app["spec"])
    out = {}
    for name, svc in graph["services"].items():
        tier = svc.get("tier") or ("edge" if name == graph["entry"] else "fog")
        out[name] = common.place(scenario, app["domain"], tier, svc.get("node"),
                                 f"app {app['name']}: service {name}")
    return out


# --- interface ------------------------------------------------------------------------------
def render(app, scenario):
    graph = load_graph(app["spec"])
    nodes = placement(app, scenario, graph)
    image = images.ref("ubench", scenario, override=app.get("params", {}).get("image"))
    mounted = dict(graph, qos=app["qos"])           # the scenario's qos replaces the graph's
    out = [common.namespace(app),
           common.configmap(app, "ubench-graph", {"graph.yaml": common.dump(mounted)})]
    for name, svc in graph["services"].items():
        env = common.env_list({"SERVICE": name, "GRAPH_FILE": "/config/graph.yaml"})
        env += common.otel_env(app, f"{app['name']}-{name}", component=name)
        container = {
            "name": "ubench", "image": image, "imagePullPolicy": images.pull_policy("ubench", scenario),
            "ports": [{"containerPort": PORT}], "env": env,
            "volumeMounts": [{"name": "graph", "mountPath": "/config"}],
            "readinessProbe": {"httpGet": {"path": "/health", "port": PORT}, "periodSeconds": 2},
        }
        stateful = float(svc.get("state_mib", 0)) > 0
        out.append(common.deployment(app, name, name, nodes[name], container, recreate=stateful,
                                     volumes=[{"name": "graph", "configMap": {"name": "ubench-graph"}}],
                                     grace_s=15))
        out.append(common.service(app, name, name, PORT))
    return common.docs(*out)


def agent_conf(app, scenario):
    graph = load_graph(app["spec"])
    comps = {}
    for name, svc in graph["services"].items():
        migrable = bool(svc.get("migrable", False))
        c = {"deployment": name, "selector": common.selector_str(app, name), "migrable": migrable}
        if migrable:
            c["tiers"] = list(svc.get("tiers") or common.TIERS)
        c["peers"] = peers(graph, name)
        c["state_mib"] = float(svc.get("state_mib", 0))
        c["cpu_s"] = cpu_s_per_request(svc)       # CPU per request: demand = arrivals x cpu_s
        if "priority" in svc:
            c["priority"] = int(svc["priority"])  # which migrable component the agent moves first
        comps[name] = c
    return {"name": app["name"], "namespace": app["namespace"], "components": comps}


def cpu_s_per_request(svc):
    jobs = svc.get("job") or []
    jobs = jobs if isinstance(jobs, list) else [jobs]
    return round(sum(float(j.get("ms", 0)) for j in jobs if j.get("type") == "cpu") / 1000.0, 6)


def migrable(graph):
    return [n for n, s in graph["services"].items() if s.get("migrable")]


def metrics_conf(app, scenario):
    graph = load_graph(app["spec"])
    a = app["name"]
    stage = "ubench_stage_duration_seconds"
    conf = {
        "app_qos": {"query": common.qos_query(app), "type": "scalar"},
        "stage_s": {"query": f'sum by (component) (rate({stage}_sum{{app="{a}"}}[30s])) / '
                             f'sum by (component) (rate({stage}_count{{app="{a}"}}[30s]))',
                    "type": "per_node", "node_label": "component"},
        **common.node_metrics(),
    }
    moving = migrable(graph)
    if moving:
        # Scalars for the agent's primary component (the first migrable one, as agent.py
        # picks it); per-component variants for policies that handle several.
        primary = moving[0]
        conf["offered_cores"] = {"query": common.offered_peak_query(app, primary), "type": "scalar"}
        conf["own_cpu_cores"] = {"query": common.own_cpu_query(app, primary), "type": "scalar"}
        conf["offered_cores_by_component"] = {
            "query": f'max_over_time((sum by (component) (app_offered_cores{{app="{a}"}}))[5m:15s])',
            "type": "per_node", "node_label": "component"}
        conf["own_cpu_cores_by_component"] = {
            "query": f'sum by (component) (label_replace(k8s_pod_cpu_utilization_ratio'
                     f'{{k8s_namespace_name="{app["namespace"]}"}}, "component", "$1", "k8s_pod_name", '
                     f'"(.+)-[a-z0-9]+-[a-z0-9]+"))',
            "type": "per_node", "node_label": "component"}
    return conf


def load_job(app, scenario, seed, run_id):
    graph = load_graph(app["spec"])
    sched = common.schedule(app, seed)
    return common.k6_job(app, f"http://{graph['entry']}:{PORT}/work", sched, run_id)


def load_duration_s(app, scenario, seed):
    return int(common.schedule(app, seed)["duration_s"])
