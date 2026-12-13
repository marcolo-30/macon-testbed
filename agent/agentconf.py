"""Agent settings read from the environment (pure functions, stdlib only).

The agent must not assume the testbed: node label keys, the metric source,
the actuator, the Kubernetes credentials and the XMPP server are configurable.
Every default reproduces the testbed behaviour of v0.6.0. Each function takes
the environment as a mapping (os.environ in the agent, a dict in the tests).
"""
import os

# Node inventory: logical field -> environment variable with its label key, default key.
NODE_LABELS = {
    "name": ("NODE_NAME_LABEL", "continuum/name"),
    "tier": ("NODE_TIER_LABEL", "continuum/tier"),
    "parent": ("NODE_PARENT_LABEL", "continuum/parent"),
    "profile": ("NODE_PROFILE_LABEL", "continuum/profile"),
    "type": ("NODE_TYPE_LABEL", "continuum/type"),
}

IN_CLUSTER_TOKEN = "/var/run/secrets/kubernetes.io/serviceaccount/token"


def in_checkout(here):
    """True when the agent runs from the testbed repository (agent/ next to macon/).

    Then the path defaults are the testbed's (../results, the generated
    kubeconfig, the agent/ dir as config dir). An installed package
    (`pip install macon-agent`, the image) uses standard ones instead:
    ./results, ~/.kube/config and the working directory.
    """
    return os.path.isdir(os.path.join(here, "..", "macon"))


def config_dir(env, here):
    """AGENT_CONFIG_DIR, else the agent/ dir (checkout) or the working directory."""
    return env.get("AGENT_CONFIG_DIR", here if in_checkout(here) else os.getcwd())


def node_label_keys(env):
    """{field: label key}. An empty variable keeps the default."""
    return {field: env.get(var) or default for field, (var, default) in NODE_LABELS.items()}


def node_from_labels(labels, keys):
    """Inventory entry {name, tier, parent, profile, type} from a node's labels,
    or None when the node has no logical name (e.g. the control plane)."""
    labels = labels or {}
    name = labels.get(keys["name"])
    if not name:
        return None
    return {field: labels.get(key) for field, key in keys.items()}


def kube_auth(env, here, token_path=IN_CLUSTER_TOKEN):
    """How to reach the Kubernetes API: ("kubeconfig", path) or ("incluster", None).

    KUBE_AUTH=kubeconfig|incluster forces one; auto (default): KUBECONFIG if set,
    else the ServiceAccount token when running in a pod, else the testbed's
    generated kubeconfig (../infra/.generated/kubeconfig-continuum.yaml) in a
    checkout, or ~/.kube/config when installed.
    """
    mode = (env.get("KUBE_AUTH") or "auto").lower()
    if in_checkout(here):
        default_path = os.path.join(here, "..", "infra", ".generated", "kubeconfig-continuum.yaml")
    else:
        default_path = os.path.join(os.path.expanduser("~"), ".kube", "config")
    if mode not in ("auto", "kubeconfig", "incluster"):
        raise ValueError(f"KUBE_AUTH must be auto, kubeconfig or incluster, not {mode!r}")
    if mode == "incluster":
        return "incluster", None
    if mode == "kubeconfig" or env.get("KUBECONFIG"):
        return "kubeconfig", env.get("KUBECONFIG") or default_path
    if env.get("KUBERNETES_SERVICE_HOST") and os.path.exists(token_path):
        return "incluster", None
    return "kubeconfig", default_path


def xmpp(env):
    """XMPP identity and server.

    jid: AGENT_USER@XMPP_DOMAIN. server: XMPP_SERVER (host to connect to; default
    the JID domain, as SPADE does). port: XMPP_PORT (5222).
    """
    domain = env.get("XMPP_DOMAIN") or "localhost"
    user = env.get("AGENT_USER") or "cluster_agent"
    port = int(env.get("XMPP_PORT") or 5222)
    if not 0 < port < 65536:
        raise ValueError(f"XMPP_PORT out of range: {port}")
    return {"jid": f"{user}@{domain}", "user": user, "domain": domain,
            "password": env.get("AGENT_PASSWORD") or "change-me",
            "server": env.get("XMPP_SERVER") or domain, "port": port,
            "allow_plain": (env.get("XMPP_ALLOW_PLAIN") or "1") == "1"}


def metric_source(env):
    """{"kind", "url"}: METRIC_SOURCE (prometheus, or module:Class) and PROMETHEUS_URL."""
    return {"kind": env.get("METRIC_SOURCE") or "prometheus",
            "url": (env.get("PROMETHEUS_URL") or "http://localhost:9090").rstrip("/"),
            "timeout_s": float(env.get("METRIC_TIMEOUT_S") or 5.0)}


def actuator(env):
    """{"kind", "node_label"}: ACTUATOR (nodeselector, or module:Class). The
    nodeSelector actuator pins the Deployment with the node-name label key."""
    return {"kind": env.get("ACTUATOR") or "nodeselector",
            "node_label": node_label_keys(env)["name"]}


def events_dir(env, here):
    """Directory of events.jsonl, or None when RESULTS_DIR is set but empty
    (events then go to stdout only, e.g. in a pod). Default: the repo's results/
    in a checkout, ./results when installed."""
    if "RESULTS_DIR" in env and not env["RESULTS_DIR"]:
        return None
    if env.get("RESULTS_DIR"):
        return env["RESULTS_DIR"]
    return os.path.join(here, "..", "results") if in_checkout(here) else os.path.join(os.getcwd(), "results")


def split_list(value):
    """Comma-separated list, blanks removed."""
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def load_plugin(spec, builtins):
    """A class from `builtins` by name, or from "package.module:Class"."""
    if spec in builtins:
        return builtins[spec]
    if ":" not in spec:
        raise ValueError(f"unknown plug-in {spec!r}: use one of {sorted(builtins)} or module:Class")
    import importlib
    module, cls = spec.split(":", 1)
    return getattr(importlib.import_module(module), cls)
