"""Renderer of `type: onco` apps: the v0.5 oncology pipeline over MQTT (apps/onco-pipeline).

Same components as k8s/apps/onco-pipeline.yaml (which stays as the v0.5/v0.6
reference), placed from the scenario instead of hard-coded nodes:
  ingest (and the scanner Job)              domain's first edge (its fog if it has no edge)
  broker, assembler, analysis, triage       domain's first fog
  archive                                   first cloud node; the domain's fog if there is none
`params.placement` ({component: node}) overrides any of them.

QoS: the app's own composite (onco_app_qos, also exported as app_qos). The
scenario's qos block only sets the SLO of its latency term (slo_ms of a simple
qos, or of the composite's latency term; default 30 s); its weights are the
onco terms latency/throughput/backlog/freshness (params.qos_weights).

params (all optional): image (onco-pipeline:dev), analysis_cpu_s (6), workers (4),
checkpoint (true), rate_scale (studies per minute per profile unit, 1; times
load.scale), qos_weights, state_mib (agent conf, 10), analysis_tiers
([edge, fog, cloud]), placement.
"""
import json

from macon.apps import common

IMAGE = "onco-pipeline:dev"
CONTEXT = "apps/onco-pipeline"
MOSQUITTO = "eclipse-mosquitto@sha256:fa12172a051310efe5bcb7a6a11b77bd5faacb82cbacd7742aa758bf024fd8e4"  # 2.1.4
COMPONENTS = ("broker", "archive", "ingest", "assembler", "analysis", "triage")
DEFAULT_WEIGHTS = {"latency": 0.4, "throughput": 0.3, "backlog": 0.2, "freshness": 0.1}
MOSQUITTO_CONF = """# Plain MQTT inside the cluster (isolated test network).
listener 1883
allow_anonymous true
persistence false
# Persistent sessions queue QoS 1 messages for a consumer that is away (migration).
max_queued_messages 20000
max_queued_bytes 400000000
log_type error
log_type warning
"""


def build(tag=IMAGE, cluster=common.CLUSTER):
    common.build_image(CONTEXT, tag, cluster)


def deployment_name(component):
    return f"onco-{component}"


def placement(app, scenario):
    """{component: initial node}."""
    d, where = app["domain"], f"app {app['name']}"
    fog = common.place(scenario, d, "fog", where=where)
    edge = common.place(scenario, d, "edge", where=where)
    cloud = scenario["clouds"][0] if scenario["clouds"] else fog
    out = {"broker": fog, "archive": cloud, "ingest": edge, "assembler": fog, "analysis": fog,
           "triage": fog, "scanner": edge}
    for comp, node in (app.get("params", {}).get("placement") or {}).items():
        if comp not in out:
            raise common.RenderError(f"{where}: params.placement: unknown component '{comp}'")
        common.node_tier(scenario, node)
        out[comp] = node
    return out


def slo_s(app):
    qos = app.get("qos") or {}
    if qos.get("kind") == "simple":
        return float(qos["slo_ms"]) / 1000
    for t in qos.get("terms") or []:
        if t.get("metric") == "latency" and "slo_ms" in t:
            return float(t["slo_ms"]) / 1000
    return 30.0


def _container(app, component, extra_env, image, port=None):
    env = common.env_list({"ROLE": component, **extra_env})
    env += common.otel_env(app, deployment_name(component))   # no component attr: stage metrics carry it
    c = {"name": "onco", "image": image, "imagePullPolicy": "Never", "env": env}
    if port:
        c["ports"] = [{"containerPort": port}]
        c["readinessProbe"] = {"httpGet": {"path": "/health", "port": port}, "periodSeconds": 3}
    return c


def render(app, scenario):
    p = app.get("params", {})
    image = p.get("image", IMAGE)
    nodes = placement(app, scenario)
    weights = p.get("qos_weights") or DEFAULT_WEIGHTS
    out = [common.namespace(app),
           common.configmap(app, "onco-broker", {"mosquitto.conf": MOSQUITTO_CONF}, "broker")]
    broker = {"name": "mosquitto", "image": MOSQUITTO, "ports": [{"containerPort": 1883}],
              "volumeMounts": [{"name": "conf", "mountPath": "/mosquitto/config"}],
              "readinessProbe": {"tcpSocket": {"port": 1883}, "periodSeconds": 3}}
    out.append(common.deployment(app, "onco-broker", "broker", nodes["broker"], broker,
                                 volumes=[{"name": "conf", "configMap": {"name": "onco-broker"}}]))
    out.append(common.service(app, "onco-broker", "broker", 1883))
    out.append(common.deployment(app, "onco-archive", "archive", nodes["archive"],
                                 _container(app, "archive", {}, image, port=8080)))
    out.append(common.service(app, "onco-archive", "archive", 8080))
    out.append(common.deployment(app, "onco-ingest", "ingest", nodes["ingest"],
                                 _container(app, "ingest", {}, image)))
    out.append(common.deployment(app, "onco-assembler", "assembler", nodes["assembler"],
                                 _container(app, "assembler", {}, image)))
    # The migrable component. Recreate: the old pod checkpoints its prior cache to the
    # archive on SIGTERM before the new one restores it (apps/onco-pipeline/DESIGN.md).
    analysis_env = {"WORKERS": p.get("workers", 4), "ANALYSIS_CPU_S": p.get("analysis_cpu_s", 6),
                    "CHECKPOINT": "1" if p.get("checkpoint", True) else "0"}
    out.append(common.deployment(app, "onco-analysis", "analysis", nodes["analysis"],
                                 _container(app, "analysis", analysis_env, image),
                                 recreate=True, grace_s=30))
    triage_env = {"SLO_S": f"{slo_s(app):g}", "QOS_WINDOW_S": 30,
                  "QOS_WEIGHTS": json.dumps(weights, separators=(",", ":"))}
    out.append(common.deployment(app, "onco-triage", "triage", nodes["triage"],
                                 _container(app, "triage", triage_env, image)))
    return common.docs(*out)


def agent_conf(app, scenario):
    p = app.get("params", {})
    comps = {"analysis": {"deployment": "onco-analysis", "selector": common.selector_str(app, "analysis"),
                          "migrable": True, "tiers": list(p.get("analysis_tiers") or common.TIERS),
                          "peers": ["broker", "archive"], "state_mib": float(p.get("state_mib", 10))}}
    for c in COMPONENTS:
        if c != "analysis":
            comps[c] = {"deployment": deployment_name(c), "selector": common.selector_str(app, c),
                        "migrable": False}
    return {"name": app["name"], "components": comps}


def metrics_conf(app, scenario):
    a = f'app="{app["name"]}"'
    return {
        "app_qos": {"query": common.qos_query(app), "type": "scalar"},
        "stage_s": {"query": f"sum by (component) (rate(onco_stage_duration_seconds_sum{{{a}}}[30s])) / "
                             f"sum by (component) (rate(onco_stage_duration_seconds_count{{{a}}}[30s]))",
                    "type": "per_node", "node_label": "component"},
        **common.node_metrics(),
        # studies arriving per second x CPU seconds per analysis, peak over 5 min
        "offered_cores": {
            "query": f'max_over_time((sum(rate(onco_studies_total{{event="arrived",{a}}}[1m])) * '
                     f'(sum(rate(onco_analysis_duration_seconds_sum{{{a}}}[5m])) / '
                     f'sum(rate(onco_analysis_duration_seconds_count{{{a}}}[5m]))))[5m:15s])',
            "type": "scalar"},
        "own_cpu_cores": {"query": common.own_cpu_query(app, "onco-analysis"), "type": "scalar"},
    }


def _schedule(app, seed):
    return common.schedule(app, seed, scale=1.0)     # load.scale goes to RATE_SCALE instead


def load_job(app, scenario, seed, run_id):
    """Scanner Job (the load) on the domain's first edge, as scripts/onco-load.sh."""
    p = app.get("params", {})
    sched = _schedule(app, seed)
    rate_scale = float(p.get("rate_scale", 1)) * float(app["load"].get("scale", 1.0))
    cm = common.configmap(app, "onco-scanner", {"schedule.json": json.dumps(sched, indent=1)}, "scanner")
    meta = {"name": "onco-scanner", "namespace": app["namespace"], "labels": common.labels(app, "scanner")}
    if run_id:
        meta["annotations"] = {"macon/run-id": str(run_id)}
    env = common.env_list({"ROLE": "scanner", "SEED": common.load_seed(app, seed), "RATE_SCALE": f"{rate_scale:g}"})
    env.append({"name": "K8S_NODE_NAME", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}})
    job = {"apiVersion": "batch/v1", "kind": "Job", "metadata": meta, "spec": {
        "backoffLimit": 0,
        "template": {"metadata": {"labels": common.labels(app, "scanner")}, "spec": {
            "restartPolicy": "Never",
            "nodeSelector": {"continuum/name": placement(app, scenario)["scanner"]},
            "containers": [{"name": "onco", "image": p.get("image", IMAGE), "imagePullPolicy": "Never",
                            "env": env, "volumeMounts": [{"name": "schedule", "mountPath": "/config"}]}],
            "volumes": [{"name": "schedule", "configMap": {"name": "onco-scanner"}}]}}}}
    return common.docs(cm, job)


def load_duration_s(app, scenario, seed):
    return int(_schedule(app, seed)["duration_s"]) + 5     # the scanner flushes for scan_s + 3 s
