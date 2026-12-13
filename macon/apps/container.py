"""Renderer of `type: container` apps: bring your own app, no Python plug-in.

The app's `spec` (a YAML file relative to the repo, or an inline mapping) lists
its components: each one is any container image that serves HTTP on `port` and
exports the application QoS contract (docs/scenario.md section 2; the Python SDK
in apps/sdk/python does it for you, apps/sdk/README.md documents it for other
languages). Spec format:

    components:
      front:
        image: registry/front@sha256:...   # pinned by digest (recommended), or
        build: apps/examples/hello         # a local build (docker build + k3d image import; with
                                           #   images.source registry: `macon images push`);
                                           #   or {context: apps, dockerfile: apps/x/Dockerfile}
        port: 8080                         # default 8080; Service <name>:<port>
        entry: true                        # exactly one entry (optional with one component)
        env: {KEY: value}                  # extra environment
        command: [...]                     # optional, overrides the image ENTRYPOINT
        args: [...]                        # optional, overrides the image CMD
        resources: {requests: {memory: 128Mi}}   # optional (node quotas are cgroups)
        health: /health                    # optional HTTP readiness path (default: TCP check)
        migrable: false                    # the agent may move it (default false)
        priority: 1                        # optional: with several migrable, lowest moves first
        tiers: [edge, fog, cloud]          # allowed tiers when moving (default: all)
        tier: edge                         # initial placement (or node: edge-2)
        state_mib: 0                       # in-memory state (Recreate strategy when > 0)
        cpu_ms: 30                         # CPU per request (demand = arrivals x cpu_ms)
        calls: [back]                      # downstream components (only for the agent's peers)
    load:                                  # the endpoint the k6 Job hits on the entry
      path: /work                          # default /work
      method: GET                          # default GET
      body: '{"n": 1}'                     # optional (a mapping is sent as JSON)
      content_type: application/json       # default application/json (with a body)
      cpu_ms_param: false                  # add ?cpu_ms=<profile cost> (default false)

Initial placement without `tier`/`node`: the entry on the domain's first edge,
the others on the domain's first fog (as ubench).
"""
import json
import re
import sys
from pathlib import Path

import yaml

from macon import images, paths
from macon.apps import common
from macon.apps.common import RenderError

DEFAULT_PORT = 8080
SPEC_KEYS = {"components", "load"}
COMPONENT_KEYS = {"image", "build", "port", "entry", "env", "command", "args", "resources", "health",
                  "migrable", "priority", "tiers", "tier", "node", "state_mib", "cpu_ms", "calls"}
LOAD_KEYS = {"path", "method", "body", "content_type", "cpu_ms_param"}
BUILD_KEYS = {"context", "dockerfile"}
RESOURCE_KEYS = {"requests", "limits"}
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
# Set by render(): an app's env must not override them (the contract depends on them)
RESERVED_ENV = {"K8S_NODE_NAME", "K8S_NODE_IP", "OTEL_SERVICE_NAME", "OTEL_RESOURCE_ATTRIBUTES",
                "OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_METRIC_EXPORT_INTERVAL", "QOS_SPEC", "QOS_WINDOW_S",
                "MACON_APP", "MACON_DOMAIN", "MACON_COMPONENT", "MACON_ENTRY", "MACON_CPU_S"}
NAME_RE = re.compile(r"^[a-z]([a-z0-9-]{0,40}[a-z0-9])?$")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
QOS_WINDOW_S = 30

_warned = set()


def _warn(msg):
    if msg not in _warned:
        _warned.add(msg)
        print(f"    [warn] {msg}", file=sys.stderr)


# --- spec ---------------------------------------------------------------------------------
def load_spec(spec, repo=None):
    """The app's validated spec: `spec` is a path (relative to the workspace, else a shipped
    example: macon.paths.find) or a mapping."""
    if spec is None:
        raise RenderError("container app needs `spec`: a file such as apps/examples/hello.yaml "
                          "or an inline mapping with `components`")
    if isinstance(spec, dict):
        return validate_spec(spec, "inline spec")
    path = Path(spec)
    path = path if path.is_absolute() else (Path(repo) / path if repo is not None else paths.find(path))
    try:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except OSError as e:
        raise RenderError(f"cannot read container spec {spec}: {e.strerror}") from None
    return validate_spec(raw, str(spec))


def _number(value, w, key):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise RenderError(f"{w}: {key} must be a number >= 0")
    return value


def _str_list(value, w, key):
    if not isinstance(value, list) or not all(isinstance(x, (str, int, float)) and not isinstance(x, bool)
                                              for x in value):
        raise RenderError(f"{w}: {key} must be a list of strings")
    return [str(x) for x in value]


def _component(name, c, w):
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise RenderError(f"{w}: name must match {NAME_RE.pattern} (a DNS label)")
    if c is None:
        c = {}
    if not isinstance(c, dict):
        raise RenderError(f"{w}: expected a mapping")
    unknown = set(c) - COMPONENT_KEYS
    if unknown:
        raise RenderError(f"{w}: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(COMPONENT_KEYS))})")
    out = dict(c)
    image, build = c.get("image"), c.get("build")
    if image is None and build is None:
        raise RenderError(f"{w}: needs `image` (pinned by digest) or `build` (a directory of the repo)")
    if image is not None and (not isinstance(image, str) or not image.strip()):
        raise RenderError(f"{w}: image must be a non-empty string")
    if build is not None:
        if isinstance(build, str):
            build = {"context": build}
        if not isinstance(build, dict) or not isinstance(build.get("context"), str):
            raise RenderError(f"{w}: build must be a directory or {{context: <dir>, dockerfile: <file>}}")
        unknown = set(build) - BUILD_KEYS
        if unknown:
            raise RenderError(f"{w}: build: unknown keys {sorted(unknown)}")
        if "dockerfile" in build and not isinstance(build["dockerfile"], str):
            raise RenderError(f"{w}: build.dockerfile must be a path")
        out["build"] = build
        # local tag: the image key if given, else <context dir>:dev
        out["image"] = image or f"{Path(build['context'].rstrip('/')).name.lower()}:dev"
    elif "@sha256:" not in image:
        _warn(f"{w}: image {image} is not pinned by digest (image@sha256:...): runs are not reproducible")
    port = c.get("port", DEFAULT_PORT)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise RenderError(f"{w}: port must be an integer 1..65535")
    out["port"] = port
    for key in ("entry", "migrable"):
        if key in c and not isinstance(c[key], bool):
            raise RenderError(f"{w}: {key} must be true or false")
    env = c.get("env") or {}
    if not isinstance(env, dict):
        raise RenderError(f"{w}: env must be a mapping NAME: value")
    for k, v in env.items():
        if not isinstance(k, str) or not ENV_RE.match(k):
            raise RenderError(f"{w}: env name {k!r} is not a valid variable name")
        if k in RESERVED_ENV:
            raise RenderError(f"{w}: env {k} is set by macon (QoS contract); remove it")
        if isinstance(v, (dict, list)) or v is None:
            raise RenderError(f"{w}: env {k} must be a string or a number")
    out["env"] = {k: (str(v).lower() if isinstance(v, bool) else str(v)) for k, v in env.items()}
    for key in ("command", "args"):
        if key in c:
            out[key] = _str_list(c[key], w, key)
    if "resources" in c:
        r = c["resources"]
        if not isinstance(r, dict) or set(r) - RESOURCE_KEYS or not all(isinstance(v, dict) for v in r.values()):
            raise RenderError(f"{w}: resources must be {{requests: {{...}}, limits: {{...}}}}")
    if "health" in c and (not isinstance(c["health"], str) or not c["health"].startswith("/")):
        raise RenderError(f"{w}: health must be an HTTP path starting with /")
    if "priority" in c and (isinstance(c["priority"], bool) or not isinstance(c["priority"], int)):
        raise RenderError(f"{w}: priority must be an integer")
    tiers = c.get("tiers")
    if tiers is not None:
        if not isinstance(tiers, list) or not tiers or any(t not in common.TIERS for t in tiers):
            raise RenderError(f"{w}: tiers must be a non-empty list of {', '.join(common.TIERS)}")
    if "tier" in c and c["tier"] not in common.TIERS:
        raise RenderError(f"{w}: tier must be one of {', '.join(common.TIERS)}")
    if "node" in c and not isinstance(c["node"], str):
        raise RenderError(f"{w}: node must be a node name (e.g. edge-2)")
    for key in ("state_mib", "cpu_ms"):
        if key in c:
            _number(c[key], w, key)
    calls = c.get("calls", [])
    if not isinstance(calls, list) or not all(isinstance(x, str) for x in calls):
        raise RenderError(f"{w}: calls must be a list of component names")
    out["calls"] = list(calls)
    return out


def _load(raw, where):
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise RenderError(f"{where}: load must be a mapping {{path, method, body}}")
    unknown = set(raw) - LOAD_KEYS
    if unknown:
        raise RenderError(f"{where}: load: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(LOAD_KEYS))})")
    path = raw.get("path", "/work")
    if not isinstance(path, str) or not path.startswith("/"):
        raise RenderError(f"{where}: load.path must start with /")
    method = str(raw.get("method", "GET")).upper()
    if method not in METHODS:
        raise RenderError(f"{where}: load.method must be one of {', '.join(METHODS)}")
    body = raw.get("body")
    if isinstance(body, (dict, list)):
        body = json.dumps(body, separators=(",", ":"))
    elif body is not None and not isinstance(body, str):
        raise RenderError(f"{where}: load.body must be a string or a mapping (sent as JSON)")
    if not isinstance(raw.get("cpu_ms_param", False), bool):
        raise RenderError(f"{where}: load.cpu_ms_param must be true or false")
    out = {"path": path, "method": method, "cpu_ms_param": raw.get("cpu_ms_param", False)}
    if body is not None:
        out["body"] = body
        out["content_type"] = str(raw.get("content_type", "application/json"))
    return out


def validate_spec(spec, where="spec"):
    """Check a container spec; return it normalised ({components, entry, load}). Raises RenderError."""
    if not isinstance(spec, dict) or not isinstance(spec.get("components"), dict) or not spec["components"]:
        raise RenderError(f"{where}: expected a mapping with a non-empty `components` mapping")
    unknown = set(spec) - SPEC_KEYS
    if unknown:
        raise RenderError(f"{where}: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(SPEC_KEYS))})")
    comps = {name: _component(name, c, f"{where}: component {name}") for name, c in spec["components"].items()}
    for name, c in comps.items():
        for callee in c["calls"]:
            if callee not in comps:
                raise RenderError(f"{where}: component {name} calls unknown component '{callee}'")
            if callee == name:
                raise RenderError(f"{where}: component {name} calls itself")
    entries = [n for n, c in comps.items() if c.get("entry")]
    if not entries and len(comps) == 1:
        entries = list(comps)
    if len(entries) != 1:
        found = f"found {', '.join(entries)}" if entries else "none found"
        raise RenderError(f"{where}: exactly one component needs `entry: true` (the one the load hits; {found})")
    if not any(c.get("migrable") for c in comps.values()):
        _warn(f"{where}: no component is `migrable: true`: the agents can only watch this app")
    return {"components": comps, "entry": entries[0], "load": _load(spec.get("load"), where)}


def peers(spec, name):
    """Components a component talks to: its callers and its callees."""
    callers = [n for n, c in spec["components"].items() if name in c["calls"]]
    return sorted(set(callers + spec["components"][name]["calls"]))


def migrable(spec):
    return [n for n, c in spec["components"].items() if c.get("migrable")]


def placement(app, scenario, spec=None):
    """{component: initial node}."""
    spec = spec or load_spec(app["spec"])
    out = {}
    for name, c in spec["components"].items():
        tier = c.get("tier") or ("edge" if name == spec["entry"] else "fog")
        out[name] = common.place(scenario, app["domain"], tier, c.get("node"),
                                 f"app {app['name']}: component {name}")
    return out


# --- interface ----------------------------------------------------------------------------
def build(tag=None, cluster=common.CLUSTER):
    """Nothing to build without an app: `macon up` calls build_app(app, scenario)."""


def build_app(app, scenario, cluster=None):
    """Every component with `build` (each image once): docker build + k3d image import
    with images.source local; nothing with registry (`macon images push` did it)."""
    comps = load_spec(app["spec"])["components"].values()
    return images.build_app_images(app, dict(scenario, infra=dict(scenario.get("infra") or {},
                                                                   cluster_name=cluster))
                                   if cluster else scenario, comps, runner=lambda cmd: common.run(cmd))


def contract_env(app, name, c, entry):
    """What the SDK (apps/sdk/python/macon_app.py) reads, plus OTLP to the node's agent."""
    env = common.otel_env(app, f"{app['name']}-{name}", component=name)
    env += common.env_list({
        "MACON_APP": app["name"], "MACON_DOMAIN": app["domain"], "MACON_COMPONENT": name,
        "MACON_ENTRY": "true" if name == entry else "false",
        "MACON_CPU_S": round(float(c.get("cpu_ms", 0)) / 1000.0, 6),
        "QOS_SPEC": json.dumps(app["qos"], separators=(",", ":")),
        "QOS_WINDOW_S": QOS_WINDOW_S,
    })
    return env


def render(app, scenario):
    spec = load_spec(app["spec"])
    nodes = placement(app, scenario, spec)
    out = [common.namespace(app)]
    for name, c in spec["components"].items():
        port = c["port"]
        image, pull = images.component_image(app, scenario, c)
        container = {"name": name, "image": image, "imagePullPolicy": pull,
                     "ports": [{"containerPort": port}],
                     # contract first, so the app's env may use $(K8S_NODE_IP), $(MACON_COMPONENT), ...
                     "env": contract_env(app, name, c, spec["entry"]) + common.env_list(c["env"])}
        for key in ("command", "args"):
            if key in c:
                container[key] = c[key]
        if "resources" in c:
            container["resources"] = c["resources"]
        probe = ({"httpGet": {"path": c["health"], "port": port}} if "health" in c
                 else {"tcpSocket": {"port": port}})
        container["readinessProbe"] = {**probe, "periodSeconds": 2}
        stateful = float(c.get("state_mib", 0)) > 0
        out.append(common.deployment(app, name, name, nodes[name], container, recreate=stateful))
        out.append(common.service(app, name, name, port))
    return common.docs(*out)


def agent_conf(app, scenario):
    spec = load_spec(app["spec"])
    comps = {}
    for name, c in spec["components"].items():
        is_migrable = bool(c.get("migrable", False))
        conf = {"deployment": name, "selector": common.selector_str(app, name), "migrable": is_migrable}
        if is_migrable:
            conf["tiers"] = list(c.get("tiers") or common.TIERS)
        conf["peers"] = peers(spec, name)
        conf["state_mib"] = float(c.get("state_mib", 0))
        conf["cpu_s"] = round(float(c.get("cpu_ms", 0)) / 1000.0, 6)
        if "priority" in c:
            conf["priority"] = int(c["priority"])
        comps[name] = conf
    return {"name": app["name"], "namespace": app["namespace"], "components": comps}


def metrics_conf(app, scenario):
    """The same names as ubench (agent policies reactive / proactive), on the contract metrics."""
    spec = load_spec(app["spec"])
    a = app["name"]
    stage = "app_stage_duration_seconds"
    conf = {
        "app_qos": {"query": common.qos_query(app), "type": "scalar"},
        "stage_s": {"query": f'sum by (component) (rate({stage}_sum{{app="{a}"}}[30s])) / '
                             f'sum by (component) (rate({stage}_count{{app="{a}"}}[30s]))',
                    "type": "per_node", "node_label": "component"},
        **common.node_metrics(),
    }
    moving = migrable(spec)
    if moving:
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
    spec = load_spec(app["spec"])
    entry = spec["entry"]
    load = spec["load"]
    url = f"http://{entry}:{spec['components'][entry]['port']}{load['path']}"
    env = {"METHOD": load["method"], "SEND_CPU_MS": "1" if load["cpu_ms_param"] else "0"}
    if "body" in load:
        env.update(BODY=load["body"], CONTENT_TYPE=load["content_type"])
    return common.k6_job(app, url, common.schedule(app, seed), run_id, extra_env=env)


def load_duration_s(app, scenario, seed):
    return int(common.schedule(app, seed)["duration_s"])
