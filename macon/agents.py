"""MACON agents as pods, generated from a scenario (docs/scenario.md, section 3).

One agent per domain (Deployment agent-<domain>, pinned to the domain's first
fog) and, with agents.cloud_agent, one monitor-only agent per cloud node
(agent-<cloud>, on that node). All live in the namespace macon-agents and use
the image of macon/images.py: built from agent/ as macon-agent:dev and imported into
k3d (images.source local), or <registry>/macon-agent@<digest> (images.source registry).

Each agent gets:
- a ConfigMap agent-<x>-conf with app.conf, metrics.conf and policy.conf
  (app.conf / metrics.conf of a domain come from the app plug-in
  macon/apps/<type>.py: agent_conf(app, scenario), metrics_conf(app, scenario));
  a domain with several apps gets, instead of app.conf / metrics.conf, one
  app-<app>.conf and metrics-<app>.conf per app and an index apps.conf (with
  each app's namespace, and priority / params from agents.per_app);
- its own ServiceAccount: a ClusterRole to get/list nodes and pods, and in the
  namespace of every app it manages a Role to get/list/watch Deployments and
  patch only the migrable ones (the actuator patches their nodeSelector);
- XMPP account agent_<x> (dashes -> underscores) with a random password per
  render, kept only in the Secret macon-agents-xmpp and in ejabberd (never printed);
- PEERS (every other agent), OFFER_NODES (its domain's nodes; cloud agent: its
  cloud), AGENT_NODE, RUN_ID, and the management plane at host.k3d.internal
  (Prometheus 9090, ejabberd 5222, OTel Collector 4317).

Events go to stdout as "MACON_EVENT <json>" lines; collect() turns the pod logs
into <outdir>/agent-<x>/events.jsonl and agent.log.

An agent manages every app of its domain (agent/README.md, "Several apps").

Documents are rendered as JSON (valid YAML). render() registers (or re-keys)
the XMPP accounts it renders through `docker exec <ejabberd> ejabberdctl`,
because their passwords exist only in the rendered Secret; pass
register=False (or passwords=...) to render without touching ejabberd.

CLI (cluster changes must run under the shared cluster lock):
  python3 -m macon.agents render  <scenario> [arm] [run_id]   # Secret values redacted
  python3 -m macon.agents build   [image]
  python3 -m macon.agents deploy  <scenario> [arm] [run_id] [image]
  python3 -m macon.agents collect <scenario> <run_id> <outdir>
  python3 -m macon.agents delete  <scenario>
A <scenario> argument is a resolved scenario as JSON (e.g. the run's
scenario.json) or a scenario YAML file when macon.scenario is available.
"""
import base64
import hashlib
import importlib
import json
import os
import secrets
import subprocess
import time
import sys
from pathlib import Path

from macon import paths

REPO = paths.REPO   # the checkout root; kept for compatibility: use macon.paths
NAMESPACE = "macon-agents"
DEFAULT_IMAGE = "macon-agent:dev"
CLUSTER = "continuum"
MGMT_HOST = "host.k3d.internal"      # the Docker host, as seen from a k3d pod
EJABBERD_CONTAINER = os.environ.get("EJABBERD_CONTAINER", "macon-ejabberd-1")
SECRET = "macon-agents-xmpp"
NODE_NAME_LABEL = "continuum/name"
EVENT_PREFIX = "MACON_EVENT "
# Arms: none (no agents), cloud (no agents, migrable components on the first cloud node),
# reactive (agents.policy), or the name of any policy in agent/policies/ (e.g. proactive,
# passive). Per-arm params: agents.arm_params.<arm>, merged over agents.params.
# Variants of an agent arm (e.g. reactive-isolated, proactive-central):
#   <arm>-isolated  no peers (PEERS empty), OFFER_NODES = its domain: each agent uses
#                   only its own domain's nodes and has nobody to ask (the ablation of
#                   the cooperation between agents);
#   <arm>-central   no Contract Net at all (PEERS and OFFER_NODES empty): an agent then
#                   uses every node of the cluster without asking (policy_lib.domain), i.e.
#                   one centralised controller; needs every app in one domain.
NO_AGENT_ARMS = ("none", "cloud")
VARIANTS = ("-isolated", "-central")


def _variant(arm):
    return next((v for v in VARIANTS if isinstance(arm, str) and arm.endswith(v)), "")


def base_arm(arm):
    """The arm without its -isolated / -central suffix."""
    v = _variant(arm)
    return arm[:-len(v)] if v else arm


def isolated(arm):
    return _variant(arm) == "-isolated"


def central(arm):
    return _variant(arm) == "-central"

# Generic metrics every agent needs (Contract Net and the qos_* policies):
# node CPU in cores and the median link RTT. An app's metrics_conf may override them.
BASE_METRICS = {
    "node_cpu_cores": {"query": "k8s_node_cpu_utilization_ratio",
                       "type": "per_node", "node_label": "continuum_node"},
    "link_rtt_ms": {"query": "histogram_quantile(0.5, sum by (le, continuum_node, peer_node) "
                             "(rate(netprobe_rtt_seconds_bucket[1m]))) * 1000",
                    "type": "per_node", "node_label": ["continuum_node", "peer_node"]},
}


# --- plan ---------------------------------------------------------------------

def xmpp_user(name):
    """agent_<name> with dashes as underscores (d1 -> agent_d1, cloud-1 -> agent_cloud_1)."""
    return "agent_" + name.replace("-", "_")


def xmpp_domain(scenario):
    return scenario.get("agents", {}).get("xmpp_domain") or os.environ.get("XMPP_DOMAIN") or "macon.local"


def _domain_nodes(scenario, domain):
    spec = scenario["domains"][domain]
    if spec.get("nodes"):
        return list(spec["nodes"])
    return [n["name"] for n in scenario.get("nodes", []) if n.get("domain") == domain]


DEFAULT_CAPACITY = {"rpi": 1.0, "gateway": 2.0, "vm": 4.0}   # agent/policy_lib.py and agent/cnp.py


def capacity_env(scenario):
    """CNP_CAPACITY_CORES when the scenario's profiles differ from the agents' built-in table."""
    from macon import topology
    table = {p: float(c) for p, c in topology.capacity_cores(scenario).items()}
    if all(DEFAULT_CAPACITY.get(p) == c for p, c in table.items()):
        return {}
    return {"CNP_CAPACITY_CORES": json.dumps(table, sort_keys=True, separators=(",", ":"))}


def plan(scenario):
    """The agents of a scenario, whatever the arm: [{name, user, kind, node, offer, app, apps}].
    A domain agent manages all the apps of its domain (apps, in scenario order;
    app = the first one or None)."""
    agents = []
    for domain in scenario["domains"]:
        apps = [a for a in scenario.get("apps", []) if a["domain"] == domain]
        agents.append({"name": f"agent-{domain}", "user": xmpp_user(domain), "kind": "domain",
                       "domain": domain, "node": scenario["domains"][domain]["fogs"][0],
                       "offer": _domain_nodes(scenario, domain),
                       "app": apps[0] if apps else None, "apps": apps})
    if scenario.get("agents", {}).get("cloud_agent", True):
        for cloud in scenario.get("clouds", []):
            agents.append({"name": f"agent-{cloud}", "user": xmpp_user(cloud), "kind": "cloud",
                           "domain": None, "node": cloud, "offer": [cloud], "app": None, "apps": []})
    return agents


def _app_module(app_type):
    modname = f"macon.apps.{app_type.replace('-', '_')}"
    try:
        return importlib.import_module(modname)
    except ModuleNotFoundError as e:
        if e.name not in (modname, "macon.apps"):
            raise
        raise RuntimeError(f"no app plug-in {modname} (macon/apps/{app_type.replace('-', '_')}.py): "
                           "it must define agent_conf(app, scenario) and metrics_conf(app, scenario)") from None


def _as_dict(value, what):
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, dict):
        raise RuntimeError(f"{what} must return a dict (or a JSON object string)")
    return value


def _app_files(app, scenario):
    """(app conf, metrics conf) of one app, from its plug-in (node CPU / link RTT added)."""
    mod = _app_module(app["type"])
    app_conf = _as_dict(mod.agent_conf(app, scenario), f"{mod.__name__}.agent_conf")
    metrics = {**BASE_METRICS,
               **_as_dict(mod.metrics_conf(app, scenario), f"{mod.__name__}.metrics_conf")}
    return app_conf, metrics


def per_app(scenario, app_name):
    """agents.per_app.<app>: {priority?, params?} (several apps in one agent)."""
    return ((scenario.get("agents", {}).get("per_app") or {}).get(app_name) or {})


def _ship_model(params, files, key="model"):
    """A relative params.model is read from the workspace (else the shipped ml/models) into the ConfigMap (files) and
    params.model points to it under /config. Returns the new params."""
    model = params.get("model")
    if model and not os.path.isabs(model):
        path = str(paths.find(model))
        if not os.path.isfile(path):
            raise RuntimeError(f"policy model {model} not found (train it first: make ml-train)")
        key = key + os.path.splitext(model)[1]                   # model.pkl / model.json
        with open(path, "rb") as f:
            files[key] = f.read()
        params = {**params, "model": f"/config/{key}"}            # the ConfigMap is mounted at /config
    return params


def agent_confs(agent, scenario, policy, params=None):
    """{"app.conf", "metrics.conf", "policy.conf"} (JSON text) of one agent; with
    several apps {"apps.conf", "app-<app>.conf", "metrics-<app>.conf", ..., "policy.conf"}."""
    apps = agent.get("apps")
    if apps is None:
        apps = [agent["app"]] if agent.get("app") else []
    app = apps[0] if apps else None
    dump = lambda d: json.dumps(d, indent=1, sort_keys=False) + "\n"
    files = {}
    passive = agent["kind"] == "cloud" or policy == "passive"
    if len(apps) > 1:
        index, out = [], {}
        for a in apps:
            app_conf, metrics = _app_files(a, scenario)
            entry = {"name": a["name"], "app_conf": f"app-{a['name']}.conf",
                     "metrics_conf": f"metrics-{a['name']}.conf", "namespace": a["namespace"]}
            extra = per_app(scenario, a["name"])
            if extra.get("priority") is not None:
                entry["priority"] = extra["priority"]
            if extra.get("params") and not passive:
                entry["params"] = _ship_model(dict(extra["params"]), files, f"model-{a['name']}")
            index.append(entry)
            out[entry["app_conf"]] = dump(app_conf)
            out[entry["metrics_conf"]] = dump(metrics)
        out = {"apps.conf": dump({"apps": index}), **out}
    elif app is not None:
        app_conf, metrics = _app_files(app, scenario)
    else:
        # Monitor-only: no components; CPU and RTT of the nodes it offers.
        app_conf = {"name": agent["name"], "components": {}}
        sel = "|".join(agent["offer"])
        metrics = {
            "node_cpu_cores": {**BASE_METRICS["node_cpu_cores"],
                               "query": f'k8s_node_cpu_utilization_ratio{{continuum_node=~"{sel}"}}'},
            "link_rtt_ms": {**BASE_METRICS["link_rtt_ms"],
                            "query": "histogram_quantile(0.5, sum by (le, continuum_node, peer_node) "
                                     f'(rate(netprobe_rtt_seconds_bucket{{continuum_node=~"{sel}"}}[1m]))) * 1000'},
        }
    if passive:
        policy_conf = {"policy": "", "params": {}}
    else:
        params = dict(params if params is not None else (scenario.get("agents", {}).get("params") or {}))
        if len(apps) == 1:                    # one app: its per_app params go into policy.conf
            params.update(per_app(scenario, app["name"]).get("params") or {})
        policy_conf = {"policy": policy, "params": _ship_model(params, files)}
    if len(apps) > 1:
        out["policy.conf"] = dump(policy_conf)
    else:
        out = {"app.conf": dump(app_conf), "metrics.conf": dump(metrics), "policy.conf": dump(policy_conf)}
    if files:
        out["_binary"] = files
    return out


def _policy_of(scenario, arm):
    """Policy file the agents of `arm` run: agents.policy for the arm "reactive" (older
    scenarios), else the policy named like the arm."""
    if base_arm(arm) in NO_AGENT_ARMS:
        raise ValueError(f"arm {arm!r} runs no agents")
    arm = base_arm(arm)
    if arm == "reactive":
        return scenario.get("agents", {}).get("policy") or "reactive"
    if paths.find(f"agent/policies/{arm}.py").is_file():
        return arm
    raise ValueError(f"arm {arm!r}: no agent/policies/{arm}.py")


def params_of(scenario, arm):
    agents = scenario.get("agents", {})
    per_arm = agents.get("arm_params") or {}
    return {**(agents.get("params") or {}), **(per_arm.get(base_arm(arm)) or {}),
            **((per_arm.get(arm) or {}) if base_arm(arm) != arm else {})}


# --- render -------------------------------------------------------------------

def _labels(scenario, extra=None):
    out = {"app.kubernetes.io/part-of": "macon", "app.kubernetes.io/component": "agent",
           "macon/scenario": scenario["name"]}
    out.update(extra or {})
    return out


def _meta(name, scenario, namespace=None, extra=None):
    meta = {"name": name, "labels": _labels(scenario, extra)}
    if namespace:
        meta["namespace"] = namespace
    return meta


def _env(pairs):
    return [{"name": k, "value": str(v)} for k, v in pairs.items()]


def mgmt_host_of(scenario):
    """Management plane host as seen from the pods: the host part of infra.collector
    (host.k3d.internal on the emulator; the management VM/machine on a real cluster)."""
    collector = (scenario.get("infra") or {}).get("collector")
    return collector.rsplit(":", 1)[0] if collector else MGMT_HOST


def render(scenario, arm, run_id, image=None, passwords=None, register=True,
           image_id=None, mgmt_host=None):
    """Kubernetes documents (JSON text, one per item) for the agents of `arm`.

    passwords: {xmpp user: password}; None = new random ones, registered in
    ejabberd unless register=False. Arm none -> [].
    """
    if arm in NO_AGENT_ARMS:
        return []
    from macon import images
    image = images.ref("agent", scenario, override=image)
    pull = images.pull_policy("agent", scenario)
    mgmt_host = mgmt_host or mgmt_host_of(scenario)
    policy = _policy_of(scenario, arm)
    params = params_of(scenario, arm)
    agents = plan(scenario)
    domain = xmpp_domain(scenario)
    if passwords is None:
        passwords = {a["user"]: secrets.token_urlsafe(18) for a in agents}
        if register:
            register_accounts(passwords, domain)
    missing = [a["user"] for a in agents if not passwords.get(a["user"])]
    if missing:
        raise ValueError(f"no XMPP password for {', '.join(missing)}")
    name = scenario["name"]
    role = f"macon-agents-{name}"
    secret_hash = hashlib.sha256(json.dumps(sorted(passwords.items())).encode()).hexdigest()[:16]
    extra_env = {k: str(v) for k, v in (scenario.get("agents", {}).get("env") or {}).items()}

    docs = [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": _meta(NAMESPACE, scenario)},
        {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
         "metadata": _meta(SECRET, scenario, NAMESPACE),
         "stringData": {a["user"]: passwords[a["user"]] for a in agents}},
        {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole",
         "metadata": _meta(role, scenario),
         "rules": [{"apiGroups": [""], "resources": ["nodes", "pods"], "verbs": ["get", "list"]}]},
        {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRoleBinding",
         "metadata": _meta(role, scenario),
         "subjects": [{"kind": "ServiceAccount", "name": a["name"], "namespace": NAMESPACE}
                      for a in agents],
         "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": role}},
    ]
    jids = {a["name"]: f"{a['user']}@{domain}" for a in agents}
    for a in agents:
        confs = agent_confs(a, scenario, policy, params)
        binary = confs.pop("_binary", {})
        app = a["app"]
        app_ns = app["namespace"] if app else NAMESPACE
        sel = {"macon/agent": a["name"]}
        docs.append({"apiVersion": "v1", "kind": "ServiceAccount",
                     "metadata": _meta(a["name"], scenario, NAMESPACE, sel)})
        # {namespace: components} of the apps it manages (one Role per namespace)
        managed = {}
        if "apps.conf" in confs:
            for entry in json.loads(confs["apps.conf"])["apps"]:
                comps = json.loads(confs[entry["app_conf"]]).get("components", {})
                managed.setdefault(entry["namespace"], {}).update(
                    {f"{entry['name']}/{n}": c for n, c in comps.items()})
        elif app:
            managed[app_ns] = json.loads(confs["app.conf"]).get("components", {})
        for ns, comps in managed.items():
            migrable = sorted({c.get("deployment", n.split("/")[-1]) for n, c in comps.items()
                               if c.get("migrable")})
            rules = [{"apiGroups": ["apps"], "resources": ["deployments"],
                      "verbs": ["get", "list", "watch"]}]
            if migrable:
                rules.append({"apiGroups": ["apps"], "resources": ["deployments"],
                              "resourceNames": migrable, "verbs": ["patch"]})
            docs += [
                {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role",
                 "metadata": _meta(f"macon-{a['name']}", scenario, ns, sel), "rules": rules},
                {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
                 "metadata": _meta(f"macon-{a['name']}", scenario, ns, sel),
                 "subjects": [{"kind": "ServiceAccount", "name": a["name"], "namespace": NAMESPACE}],
                 "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role",
                             "name": f"macon-{a['name']}"}},
            ]
        cm = {"apiVersion": "v1", "kind": "ConfigMap",
              "metadata": _meta(f"{a['name']}-conf", scenario, NAMESPACE, sel), "data": confs}
        if binary:
            cm["binaryData"] = {k: base64.b64encode(v).decode() for k, v in binary.items()}
        docs.append(cm)
        env = {
            "AGENT_USER": a["user"], "XMPP_DOMAIN": domain,
            "XMPP_SERVER": mgmt_host, "XMPP_PORT": 5222,
            "PROMETHEUS_URL": f"http://{mgmt_host}:9090",
            "OTLP_ENDPOINT": f"http://{mgmt_host}:4317",
            "OTEL_SERVICE_NAME": f"macon-{a['name']}",
            "RUN_ID": run_id, "RESULTS_DIR": "",            # events: stdout only
            "AGENT_CONFIG_DIR": "/config", "APP_CONF": "app.conf",
            "METRICS_CONF": "metrics.conf", "POLICY_CONF": "policy.conf",
            "APP_NAMESPACE": app_ns, "AGENT_NODE": a["node"],
            **({"APPS_CONF": "apps.conf"} if "apps.conf" in confs else {}),
            # -isolated: no peers (own domain only); -central: no Contract Net (all nodes)
            "PEERS": "" if base_arm(arm) != arm else ",".join(j for n, j in jids.items() if n != a["name"]),
            "OFFER_NODES": "" if central(arm) else ",".join(a["offer"]),
            "HOME": "/tmp",
            **capacity_env(scenario),
            **extra_env,
        }
        annotations = {"macon/run-id": run_id, "macon/secret": secret_hash,
                       "macon/config": hashlib.sha256(json.dumps(confs, sort_keys=True)
                                                      .encode()).hexdigest()[:16]}
        if image_id:
            annotations["macon/image-id"] = image_id
        docs.append({
            "apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": _meta(a["name"], scenario, NAMESPACE, sel),
            "spec": {
                "replicas": 1,
                "strategy": {"type": "Recreate"},     # never two agents with one JID
                "selector": {"matchLabels": sel},
                "template": {
                    "metadata": {"labels": _labels(scenario, sel), "annotations": annotations},
                    "spec": {
                        "serviceAccountName": a["name"],
                        "nodeSelector": {NODE_NAME_LABEL: a["node"]},
                        "terminationGracePeriodSeconds": 20,
                        "securityContext": {"runAsNonRoot": True, "runAsUser": 1000,
                                            "runAsGroup": 1000},
                        "containers": [{
                            "name": "agent", "image": image, "imagePullPolicy": pull,
                            "env": _env(env) + [{"name": "AGENT_PASSWORD", "valueFrom": {
                                "secretKeyRef": {"name": SECRET, "key": a["user"]}}}],
                            "resources": {"requests": {"cpu": "50m", "memory": "128Mi"},
                                          "limits": {"memory": "512Mi"}},
                            "securityContext": {"allowPrivilegeEscalation": False,
                                                "readOnlyRootFilesystem": True,
                                                "capabilities": {"drop": ["ALL"]}},
                            "volumeMounts": [{"name": "conf", "mountPath": "/config", "readOnly": True},
                                             {"name": "tmp", "mountPath": "/tmp"}],
                        }],
                        "volumes": [{"name": "conf", "configMap": {"name": f"{a['name']}-conf"}},
                                    {"name": "tmp", "emptyDir": {}}],
                    },
                },
            },
        })
    return [json.dumps(d, indent=1) for d in docs]


def redact(docs):
    """The documents with Secret values replaced (safe to print or store)."""
    out = []
    for text in docs:
        d = json.loads(text)
        if d.get("kind") == "Secret":
            for key in ("stringData", "data"):
                if key in d:
                    d[key] = {k: "<redacted>" for k in d[key]}
        out.append(json.dumps(d, indent=1))
    return out


# --- side effects ------------------------------------------------------------

def _kubeconfig():
    return os.environ.get("KUBECONFIG") or str(paths.workspace() / "infra" / ".generated" / "kubeconfig-continuum.yaml")


def kubectl(args, input=None, check=True):
    cmd = ["kubectl", "--kubeconfig", _kubeconfig()] + list(args)
    p = subprocess.run(cmd, input=input, text=True, capture_output=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args[:3])} failed: {p.stderr.strip()}")
    return p


def _ejabberdctl(args):
    """Run ejabberdctl in the management-plane container. Arguments may hold a
    password: they are never printed, nor is the command line on error."""
    p = subprocess.run(["docker", "exec", EJABBERD_CONTAINER, "ejabberdctl"] + list(args),
                       text=True, capture_output=True)
    out = (p.stdout + p.stderr).strip()
    return p.returncode, out


def register_accounts(passwords, domain):
    """Create each XMPP account, or set its password if it exists (idempotent)."""
    for user, password in passwords.items():
        code, out = _ejabberdctl(["register", user, domain, password])
        if code != 0 and "already registered" in out:
            # ejabberd 26 has no change_password command: re-create the account.
            # Unregistering a connected user is asynchronous, so retry briefly.
            _ejabberdctl(["unregister", user, domain])
            for _ in range(10):
                code, out = _ejabberdctl(["register", user, domain, password])
                if code == 0 or "already registered" not in out:
                    break
                time.sleep(1)
        if code != 0:
            raise RuntimeError(f"ejabberdctl could not register {user}@{domain} (exit {code}); "
                               f"is {EJABBERD_CONTAINER} running?")


def unregister_accounts(users, domain):
    for user in users:
        _ejabberdctl(["unregister", user, domain])


def build(image=DEFAULT_IMAGE, cluster=CLUSTER, scenario=None):
    """docker build agent/ -> image, then k3d image import (same tag: the
    Deployment's macon/image-id annotation restarts the pods on deploy).
    With a scenario, macon/images.py decides (images.source registry: nothing to build)."""
    from macon import images
    quiet = lambda cmd: subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)  # noqa: E731
    if scenario is not None:
        if not images.ensure(scenario, ["agent"], runner=quiet, quiet=True):
            return None
        return image_id(images.ref("agent", scenario))
    images.build_local(image, "agent", cluster, runner=quiet, quiet=True)
    return image_id(image)


def image_id(image=DEFAULT_IMAGE):
    p = subprocess.run(["docker", "image", "inspect", "-f", "{{.Id}}", image],
                       text=True, capture_output=True)
    return p.stdout.strip().split(":")[-1][:16] or None


def deploy(scenario, arm, run_id, image=None, wait_s=180):
    """Render (registering the XMPP accounts), apply and wait for the rollouts."""
    from macon import images
    local = images.source(scenario) == "local"
    image = images.ref("agent", scenario, override=image)
    docs = render(scenario, arm, run_id, image=image, image_id=image_id(image) if local else None)
    if not docs:
        return []
    kubectl(["apply", "-f", "-"], input="\n---\n".join(docs))
    names = [json.loads(d)["metadata"]["name"] for d in docs if json.loads(d)["kind"] == "Deployment"]
    for n in names:
        kubectl(["-n", NAMESPACE, "rollout", "status", f"deployment/{n}", f"--timeout={wait_s}s"])
    return names


def collect(scenario, run_id, outdir):
    """Logs of each agent pod of the scenario -> <outdir>/<agent>/agent.log and
    events.jsonl (the MACON_EVENT lines of this run_id). Returns {agent: events}."""
    pods = json.loads(kubectl(["-n", NAMESPACE, "get", "pods", "-l",
                               f"macon/scenario={scenario['name']}", "-o", "json"],
                              check=False).stdout or '{"items": []}')["items"]
    logs_of, events_of = {}, {}
    for pod in sorted(pods, key=lambda p: p["metadata"]["creationTimestamp"]):
        agent = pod["metadata"]["labels"].get("macon/agent")
        if not agent:
            continue
        name = pod["metadata"]["name"]
        logs = ""
        restarts = sum(c.get("restartCount", 0) for c in pod.get("status", {}).get("containerStatuses", []))
        if restarts:
            logs += kubectl(["-n", NAMESPACE, "logs", name, "--previous"], check=False).stdout
        logs += kubectl(["-n", NAMESPACE, "logs", name], check=False).stdout
        events = []
        for line in logs.splitlines():
            if line.startswith(EVENT_PREFIX):
                try:
                    if json.loads(line[len(EVENT_PREFIX):]).get("run_id") not in (run_id, None):
                        continue
                except ValueError:
                    continue
                events.append(line[len(EVENT_PREFIX):])
        logs_of[agent] = logs_of.get(agent, "") + logs
        events_of[agent] = events_of.get(agent, []) + events
    for agent, logs in logs_of.items():
        d = Path(outdir) / agent
        d.mkdir(parents=True, exist_ok=True)
        (d / "agent.log").write_text(logs, encoding="utf-8")
        (d / "events.jsonl").write_text("".join(e + "\n" for e in events_of[agent]), encoding="utf-8")
    return {agent: len(events) for agent, events in events_of.items()}


def check(scenario, expected, counts):
    """Problems with the agent pods of a run, after collect(): [] when healthy.

    expected: the agent names deployed for the run; counts: collect()'s events per
    agent. An agent fails the run if its pod is missing, not running, restarted
    (its knowledge was lost mid-run), or logged no event: a healthy agent emits
    cnp_started as soon as it is on XMPP, so none means it never got there."""
    pods = json.loads(kubectl(["-n", NAMESPACE, "get", "pods", "-l",
                               f"macon/scenario={scenario['name']}", "-o", "json"],
                              check=False).stdout or '{"items": []}')["items"]
    by_agent = {}
    for pod in pods:
        agent = pod["metadata"]["labels"].get("macon/agent")
        if agent:
            by_agent.setdefault(agent, []).append(pod)
    problems = []
    for agent in expected:
        mine = by_agent.get(agent, [])
        if not mine:
            problems.append(f"{agent}: no pod")
            continue
        statuses = [c for p in mine for c in p.get("status", {}).get("containerStatuses", [])]
        restarts = sum(c.get("restartCount", 0) for c in statuses)
        if restarts:
            problems.append(f"{agent}: restarted {restarts} time(s) (see {agent}/agent.log)")
        if not any(p.get("status", {}).get("phase") == "Running" for p in mine):
            problems.append(f"{agent}: pod not running ({mine[-1].get('status', {}).get('phase')})")
        if not counts.get(agent):
            problems.append(f"{agent}: no events (never logged in to XMPP? see {agent}/agent.log)")
    return problems


def delete(scenario, xmpp=True):
    """Remove the scenario's agents: namespace macon-agents, cluster RBAC, the
    Roles in the app namespaces, and (xmpp=True) their XMPP accounts."""
    sel = f"macon/scenario={scenario['name']}"
    kubectl(["delete", "clusterrolebinding,clusterrole", "-l", sel, "--ignore-not-found"], check=False)
    kubectl(["delete", "rolebinding,role", "-A", "-l", sel, "--ignore-not-found"], check=False)
    kubectl(["delete", "namespace", NAMESPACE, "--ignore-not-found", "--wait=true"], check=False)
    if xmpp:
        unregister_accounts([a["user"] for a in plan(scenario)], xmpp_domain(scenario))


# --- CLI ----------------------------------------------------------------------

def _load_scenario(path):
    if path.endswith(".json"):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    from macon import scenario as sc       # scenario tooling (YAML)
    return sc.load(path)


def main(argv):
    if not argv or argv[0] not in ("render", "build", "deploy", "collect", "delete"):
        print(__doc__.split("CLI", 1)[1])
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "build":
        print(build(*(args[:1] or [DEFAULT_IMAGE])))
        return 0
    scenario = _load_scenario(args[0])
    if cmd == "render":
        arm = args[1] if len(args) > 1 else "reactive"
        run = args[2] if len(args) > 2 else f"{scenario['name']}-render"
        print("\n---\n".join(redact(render(scenario, arm, run, register=False))))
    elif cmd == "deploy":
        arm = args[1] if len(args) > 1 else "reactive"
        run = args[2] if len(args) > 2 else f"{scenario['name']}-{arm}"
        print(" ".join(deploy(scenario, arm, run, image=args[3] if len(args) > 3 else None)))
    elif cmd == "collect":
        print(json.dumps(collect(scenario, args[1], args[2])))
    elif cmd == "delete":
        delete(scenario)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
