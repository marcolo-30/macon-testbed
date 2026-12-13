"""Renderer of `type: qos-app` apps: the v0.3 single-service app (apps/qos-app).

One Deployment `qos-app` (component qos-app) on the domain's first edge, its
Service, and a k6 load (loadgen/load.js) whose cpu_ms per request comes from the
load profile. QoS: the scenario's qos block (simple), computed by the app.

params (all optional): image (default qos-app:dev), node (initial node),
workers (uvicorn processes, default 4), tiers (allowed when migrating).
"""
import json

from macon import images
from macon.apps import common

IMAGE = "qos-app:dev"
CONTEXT = "apps/qos-app"
COMPONENT = "qos-app"
PORT = 8080


def build(tag=IMAGE, cluster=common.CLUSTER, scenario=None):
    """Local source: build + import (macon/images.py); registry: nothing to build."""
    if scenario is not None:
        return images.ensure(scenario, ["qos-app"])
    common.build_image(CONTEXT, tag, cluster)


def placement(app, scenario):
    p = app.get("params", {})
    return {COMPONENT: common.place(scenario, app["domain"], "edge", p.get("node"),
                                    f"app {app['name']}")}


def render(app, scenario):
    p = app.get("params", {})
    node = placement(app, scenario)[COMPONENT]
    env = common.otel_env(app, COMPONENT, component=COMPONENT)
    env += common.env_list({"QOS_SPEC": json.dumps(app["qos"], separators=(",", ":")),
                            "QOS_WINDOW_S": 30, "WORKERS": p.get("workers", 4)})
    container = {
        "name": "qos-app", "image": images.ref("qos-app", scenario, override=p.get("image")),
        "imagePullPolicy": images.pull_policy("qos-app", scenario),
        "ports": [{"containerPort": PORT}], "env": env,
        "readinessProbe": {"httpGet": {"path": "/health", "port": PORT}, "periodSeconds": 3},
    }
    return common.docs(common.namespace(app),
                       common.deployment(app, COMPONENT, COMPONENT, node, container),
                       common.service(app, COMPONENT, COMPONENT, PORT))


def agent_conf(app, scenario):
    tiers = list(app.get("params", {}).get("tiers") or common.TIERS)
    return {"name": app["name"], "components": {
        COMPONENT: {"deployment": COMPONENT, "selector": common.selector_str(app, COMPONENT),
                    "migrable": True, "tiers": tiers, "peers": [], "state_mib": 0.0}}}


def metrics_conf(app, scenario):
    a = app["name"]
    d = "app_request_duration_seconds"
    return {
        "app_qos": {"query": common.qos_query(app), "type": "scalar"},
        "stage_s": {"query": f'sum by (component) (rate({d}_sum{{app="{a}"}}[30s])) / '
                             f'sum by (component) (rate({d}_count{{app="{a}"}}[30s]))',
                    "type": "per_node", "node_label": "component"},
        **common.node_metrics(),
        "offered_cores": {"query": common.offered_peak_query(app, COMPONENT), "type": "scalar"},
        "own_cpu_cores": {"query": common.own_cpu_query(app, COMPONENT), "type": "scalar"},
    }


def load_job(app, scenario, seed, run_id):
    return common.k6_job(app, f"http://{COMPONENT}:{PORT}/work", common.schedule(app, seed), run_id)


def load_duration_s(app, scenario, seed):
    return int(common.schedule(app, seed)["duration_s"])
