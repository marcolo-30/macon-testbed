"""Measurement layer inside the cluster, shared by every backend.

One OpenTelemetry agent DaemonSet per logical node (pinned with the
continuum/name label, so every metric carries continuum.node/tier/profile/type)
plus the network probe DaemonSet, and the namespace / RBAC / ConfigMap they need.
Sources: k8s/base/otel-agent.yaml, k8s/base/otel-agent-daemonset.yaml.tftpl,
k8s/base/netprobe.yaml (what infra/main.tf applied).
"""
import hashlib
import json
import re

import yaml

from macon import images, paths
from macon.topology import node_profile

BASE = paths.resource("k8s", "base")
OTEL_BASE = BASE / "otel-agent.yaml"
OTEL_DS = BASE / "otel-agent-daemonset.yaml.tftpl"
NETPROBE = BASE / "netprobe.yaml"
NAMESPACE = "observability"
# Collector endpoint written in k8s/base/otel-agent.yaml (replaced by the backend's)
BASE_COLLECTOR = "host.k3d.internal:4317"
_VAR = re.compile(r"\$\{(name|tier|profile|type)\}")


def _template(text, values):
    """Terraform-style ${name} / ${tier} / ${profile} / ${type} placeholders only."""
    return _VAR.sub(lambda m: str(values[m.group(1)]), text)


def base_docs(collector_endpoint):
    docs = [d for d in yaml.safe_load_all(OTEL_BASE.read_text()) if d]
    found = False
    for d in docs:
        if d.get("kind") == "ConfigMap" and d["metadata"]["name"] == "otel-agent-config":
            conf = d["data"]["config.yaml"]
            if f"endpoint: {BASE_COLLECTOR}" not in conf:
                raise RuntimeError(f"{OTEL_BASE}: exporter endpoint {BASE_COLLECTOR} not found")
            d["data"]["config.yaml"] = conf.replace(f"endpoint: {BASE_COLLECTOR}", f"endpoint: {collector_endpoint}")
            found = True
    if not found:
        raise RuntimeError(f"{OTEL_BASE}: ConfigMap otel-agent-config not found")
    return docs


NODE_TYPES = {"k3d": "sim", "existing": "real"}     # continuum.type attribute per backend


def agent_daemonset(node, profile, node_type="sim"):
    text = _template(OTEL_DS.read_text(), {"name": node["name"], "tier": node["tier"], "profile": profile,
                                           "type": node_type})
    return yaml.safe_load(text)


def netprobe_docs(scenario=None):
    """k8s/base/netprobe.yaml with the image and pull policy of the scenario's images
    source (macon/images.py: netprobe:dev imported into k3d, or the registry digest)."""
    docs = [d for d in yaml.safe_load_all(NETPROBE.read_text()) if d]
    found = False
    for d in docs:
        if d.get("kind") == "DaemonSet" and d["metadata"]["name"] == "netprobe":
            for c in d["spec"]["template"]["spec"]["containers"]:
                if c["name"] == "netprobe":
                    c["image"] = images.ref("netprobe", scenario)
                    c["imagePullPolicy"] = images.pull_policy("netprobe", scenario)
                    found = True
    if not found:
        raise RuntimeError(f"{NETPROBE}: DaemonSet netprobe with container netprobe not found")
    return docs


def render(scenario, collector_endpoint):
    """Every object of the measurement layer, in apply order (list of dicts)."""
    docs = base_docs(collector_endpoint)
    for n in scenario["nodes"]:
        node_type = NODE_TYPES.get((scenario.get("infra") or {}).get("backend", "k3d"), "sim")
        docs.append(agent_daemonset(n, node_profile(scenario, n)["profile"], node_type))
    return docs + netprobe_docs(scenario)


def agent_names(scenario):
    return [f"otel-agent-{n['name']}" for n in scenario["nodes"]]


def digest(docs):
    return hashlib.sha256(json.dumps(docs, sort_keys=True).encode()).hexdigest()


def differs(scenario, kube, collector_endpoint):
    """True if applying render() would change the live objects (kubectl diff; read-only).

    Also True when a stale otel-agent-* DaemonSet (a node no longer in the
    scenario, or an older single / per-tier layout) would be deleted.
    """
    docs = render(scenario, collector_endpoint)
    # kubectl diff cannot dry-run objects whose namespace does not exist yet (a
    # cluster created but never completed, e.g. `up` interrupted): that is a change.
    namespaces = {d["metadata"].get("namespace") for d in docs} | {NAMESPACE}
    for ns in sorted(n for n in namespaces if n):
        if kube.run(["get", "namespace", ns], check=False).returncode != 0:
            return True
    p = kube.run(["diff", "-f", "-"], input=yaml.safe_dump_all(docs, sort_keys=False), check=False)
    if p.returncode not in (0, 1):
        raise RuntimeError(f"kubectl diff failed: {(p.stderr or '').strip()}")
    return p.returncode == 1 or bool(stale_daemonsets(scenario, kube))


def stale_daemonsets(scenario, kube):
    p = kube.run(["-n", NAMESPACE, "get", "ds", "-o", "name"], check=False)
    if p.returncode != 0:
        return []
    live = [line.split("/", 1)[1] for line in p.stdout.split() if "/" in line]
    want = set(agent_names(scenario))
    return [d for d in live if d.startswith("otel-agent") and d not in want]


def apply(scenario, kube, collector_endpoint, log=print, restart=False, timeout_s=180):
    """Apply the measurement layer and wait for it.

    restart=True: rollout restart the netprobe DaemonSet (its image was re-imported
    under the same tag). Stale otel-agent-* DaemonSets are deleted.
    """
    docs = render(scenario, collector_endpoint)
    stale = stale_daemonsets(scenario, kube)
    if stale:
        log(f"    delete stale DaemonSets: {', '.join(stale)}")
        if not kube.dry_run:
            kube.run(["-n", NAMESPACE, "delete", "ds", *stale, "--ignore-not-found"])
    kube.apply(docs)
    if kube.dry_run:
        return
    if restart:
        log("    rollout restart ds/netprobe (image re-imported)")
        kube.run(["-n", NAMESPACE, "rollout", "restart", "ds/netprobe"])
    names = agent_names(scenario)
    # netprobe rolls one node at a time (~30 s each with the default grace period),
    # so its wait grows with the node count.
    netprobe_timeout = max(timeout_s, 60 * len(names))
    for ds in names + ["netprobe"]:
        t = netprobe_timeout if ds == "netprobe" else timeout_s
        kube.run(["-n", NAMESPACE, "rollout", "status", f"ds/{ds}", f"--timeout={t}s"])
