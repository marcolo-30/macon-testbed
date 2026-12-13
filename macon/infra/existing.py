"""Bring-your-own-cluster backend: MACON on a Kubernetes cluster that already exists.

The scenario carries the connection in an `infra` block:

    infra:
      backend: existing
      kubeconfig: ~/.kube/macon.yaml     # path; ~ expanded, relative = from the current directory
      collector: 10.0.1.5:4317           # OTel Collector of the management plane (host:port), seen from the nodes
      prometheus_url: http://10.0.1.5:9090
      label_nodes: false                 # true: label the nodes listed in `nodes` (nothing else)
      nodes:                             # only with label_nodes: true; logical name -> Kubernetes node name
        edge-1: rpi-kitchen
        fog-1: nuc-1
      emulate_latency: false             # true: netem per link (scenario link profiles), privileged DaemonSet

What `up` does, and nothing more:

1. checks that the cluster answers with that kubeconfig (the file is passed by
   path only, never read or printed);
2. maps every logical node of the scenario to a real node, by the existing
   `continuum/name` label, or (label_nodes: true) by the explicit `nodes`
   mapping, labelling those nodes with continuum/name, tier, profile, type and
   parent (edges). It taints nothing and labels no other node. The labels it
   adds are recorded in node annotations so `down` removes exactly those;
3. checks that the tier / parent labels match the scenario (a mismatch stops
   `up`), and warns about profile labels or CPU counts that differ;
4. calls macon.infra.incluster.apply (one OTel agent per node + netprobe);
5. with emulate_latency: true, a DaemonSet in namespace macon-netem applies tc
   netem on each node's host network with the scenario's link profiles. It needs
   hostNetwork and CAP_NET_ADMIN on every mapped node and replaces the root
   qdisc of the interface that reaches the peers: never on a shared or
   production cluster.

No CPU limits are applied: real nodes keep their real hardware. Changes to the
nodes (labels, netem) need yes=True. `down` removes what `up` created and never
the cluster.
"""
import hashlib
import json
import os
import re
import subprocess

from macon import topology
from macon.kube import Kube

BACKEND = "existing"
KEYS = ("backend", "kubeconfig", "collector", "prometheus_url", "label_nodes", "nodes", "emulate_latency")
LABEL_KEYS = ("continuum/name", "continuum/tier", "continuum/profile", "continuum/type", "continuum/parent")
NODE_TYPE = "real"               # continuum/type of nodes labelled here (the emulator uses "sim")
ANNOTATION = "macon/labels-added"           # comma-separated label keys that `up` added
ANNOTATION_SCENARIO = "macon/labelled-by"   # scenario name
NETEM_NS = "macon-netem"
NETEM_NAME = "macon-netem"
# Same image and digest as scripts/netem-apply.sh
NETEM_IMAGE = "nicolaka/netshoot@sha256:b09d9b21381f47a79b3cbcb30da25266dc17186ea00ae65e99fdc51396f48e70"
HOSTPORT_RE = re.compile(r"^\[?[A-Za-z0-9.:-]+\]?:([0-9]{1,5})$")


class InfraError(ValueError):
    """Invalid infra block or a cluster that does not match the scenario: the message says what to fix."""


# --- configuration -------------------------------------------------------------

def config(scenario):
    """Validated infra block with defaults filled (raises InfraError)."""
    raw = scenario.get("infra")
    if not isinstance(raw, dict):
        raise InfraError("infra: expected a mapping with backend: existing, kubeconfig, collector, prometheus_url")
    unknown = sorted(set(raw) - set(KEYS))
    if unknown:
        raise InfraError(f"infra: unknown key(s) {', '.join(map(str, unknown))} (allowed: {', '.join(KEYS)})")
    if raw.get("backend") != BACKEND:
        raise InfraError(f"infra.backend: expected '{BACKEND}', got {raw.get('backend')!r}")
    for k in ("kubeconfig", "collector", "prometheus_url"):
        if not isinstance(raw.get(k), str) or not raw[k].strip():
            raise InfraError(f"infra.{k}: required (a non-empty string)")
    m = HOSTPORT_RE.match(raw["collector"])
    if not m or not 1 <= int(m.group(1)) <= 65535:
        raise InfraError(f"infra.collector: expected <host>:<port> as seen from the nodes, got {raw['collector']!r}")
    if not re.match(r"^https?://[^/\s]+", raw["prometheus_url"]):
        raise InfraError(f"infra.prometheus_url: expected http(s)://<host>:<port>, got {raw['prometheus_url']!r}")
    for k in ("label_nodes", "emulate_latency"):
        if not isinstance(raw.get(k, False), bool):
            raise InfraError(f"infra.{k}: expected true or false")
    label = raw.get("label_nodes", False)
    nodes = raw.get("nodes")
    names = [n["name"] for n in scenario["nodes"]]
    if nodes is not None and not label:
        raise InfraError("infra.nodes: only used with label_nodes: true (without it, nodes are found by their "
                         "continuum/name label)")
    if label:
        if not isinstance(nodes, dict) or not nodes:
            raise InfraError("infra.nodes: label_nodes: true needs the mapping {logical name: Kubernetes node}, "
                             f"one entry per scenario node ({', '.join(names)})")
        extra = sorted(set(nodes) - set(names))
        missing = [n for n in names if n not in nodes]
        if extra:
            raise InfraError(f"infra.nodes: unknown logical node(s) {', '.join(extra)} (scenario: {', '.join(names)})")
        if missing:
            raise InfraError(f"infra.nodes: no Kubernetes node for {', '.join(missing)}")
        for k, v in nodes.items():
            if not isinstance(v, str) or not v:
                raise InfraError(f"infra.nodes.{k}: expected a Kubernetes node name")
        seen = {}
        for k, v in nodes.items():
            if v in seen:
                raise InfraError(f"infra.nodes: {seen[v]} and {k} both map to node {v}")
            seen[v] = k
    return {
        "backend": BACKEND,
        "kubeconfig": os.path.abspath(os.path.expanduser(raw["kubeconfig"])),
        "collector": raw["collector"],
        "prometheus_url": raw["prometheus_url"].rstrip("/"),
        "label_nodes": label,
        "nodes": dict(nodes) if label else None,
        "emulate_latency": raw.get("emulate_latency", False),
    }


def endpoints(scenario):
    """Management plane as seen from the pods: {"mgmt_host", "collector", "prometheus_url"}.

    mgmt_host (the collector's host) is where the agents find ejabberd (5222).
    """
    cfg = config(scenario)
    host = cfg["collector"].rsplit(":", 1)[0].strip("[]")
    return {"mgmt_host": host, "collector": cfg["collector"], "prometheus_url": cfg["prometheus_url"]}


class ClusterKube(Kube):
    """Kube bound to one kubeconfig path (the infra block's, not $KUBECONFIG)."""

    def __init__(self, path, dry_run=False, log=print):
        super().__init__(dry_run=dry_run, log=log)
        self.kubeconfig_path = path

    def run(self, args, input=None, check=True, capture=True):
        cmd = ["kubectl", "--kubeconfig", self.kubeconfig_path] + list(args)
        p = subprocess.run(cmd, input=input, text=True, capture_output=capture)
        if check and p.returncode != 0:
            raise RuntimeError(f"kubectl {' '.join(args[:3])} failed: {(p.stderr or '').strip()}")
        return p


def _kube(cfg, kube, log):
    return kube if kube is not None else ClusterKube(cfg["kubeconfig"], log=log)


# --- node mapping ------------------------------------------------------------------

def _cluster_nodes(kube):
    """[{"name", "labels", "annotations", "ip", "cpus", "ready"}] of every node."""
    items = json.loads(kube.run(["get", "nodes", "-o", "json"]).stdout)["items"]
    out = []
    for it in items:
        meta, st = it["metadata"], it.get("status", {})
        ip = next((a["address"] for a in st.get("addresses", []) if a.get("type") == "InternalIP"), None)
        cpu = st.get("capacity", {}).get("cpu")
        ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in st.get("conditions", []))
        out.append({"name": meta["name"], "labels": meta.get("labels", {}) or {},
                    "annotations": meta.get("annotations", {}) or {}, "ip": ip, "cpus": _cpus(cpu),
                    "ready": ready})
    return out


def _cpus(q):
    """Kubernetes CPU quantity ('4', '3500m') -> number, None if absent."""
    if q is None:
        return None
    q = str(q)
    v = float(q[:-1]) / 1000 if q.endswith("m") else float(q)
    return int(v) if v.is_integer() else v


def want_labels(scenario, node):
    """The continuum/* labels a scenario node should carry."""
    p = topology.node_profile(scenario, node)
    lab = {"continuum/name": node["name"], "continuum/tier": node["tier"], "continuum/profile": p["profile"],
           "continuum/type": NODE_TYPE}
    if node.get("parent"):
        lab["continuum/parent"] = node["parent"]
    return lab


def mapping(scenario, cfg, cluster):
    """Map logical nodes to Kubernetes nodes.

    Returns (mapping {logical: k8s node}, label changes {k8s node: {key: value}},
    errors [str], warnings [str]). Errors make `up` stop; nothing is changed here.
    """
    by_name = {n["name"]: n for n in cluster}
    errors, warnings, changes, out = [], [], {}, {}
    if cfg["label_nodes"]:
        for logical, k8s in cfg["nodes"].items():
            if k8s not in by_name:
                errors.append(f"{logical}: Kubernetes node '{k8s}' not found "
                              f"(nodes: {', '.join(sorted(by_name)) or 'none'})")
                continue
            out[logical] = k8s
        mapped = set(out.values())
        for n in cluster:
            other = n["labels"].get("continuum/name")
            if other in out and n["name"] not in mapped:
                errors.append(f"{other}: node {n['name']} already carries continuum/name={other}, but infra.nodes maps "
                              f"{other} to {out[other]}; remove that label first "
                              f"(kubectl label node {n['name']} continuum/name-)")
        for node in scenario["nodes"]:
            k8s = out.get(node["name"])
            if k8s is None:
                continue
            have = by_name[k8s]["labels"]
            diff = {k: v for k, v in want_labels(scenario, node).items() if have.get(k) != v}
            if not node.get("parent") and "continuum/parent" in have:
                diff["continuum/parent"] = None          # a fog / cloud has no parent
            if diff:
                changes[k8s] = diff
    else:
        for node in scenario["nodes"]:
            found = [n["name"] for n in cluster if n["labels"].get("continuum/name") == node["name"]]
            if not found:
                errors.append(f"{node['name']}: no node has the label continuum/name={node['name']} (label it, "
                              "or set infra.label_nodes: true with infra.nodes)")
            elif len(found) > 1:
                errors.append(f"{node['name']}: several nodes carry continuum/name={node['name']} "
                              f"({', '.join(sorted(found))})")
            else:
                out[node["name"]] = found[0]
    # Labels as they will be after `up`: check tier / parent / profile against the scenario
    for node in scenario["nodes"]:
        k8s = out.get(node["name"])
        if k8s is None:
            continue
        info = by_name[k8s]
        after = {k: v for k, v in dict(info["labels"], **changes.get(k8s, {})).items() if v is not None}
        want = want_labels(scenario, node)
        for key in ("continuum/tier", "continuum/parent"):
            if after.get(key) != want.get(key):
                errors.append(f"{node['name']} ({k8s}): label {key}={after.get(key, '(none)')}, "
                              f"scenario {want.get(key, '(none)')}")
        if after.get("continuum/profile") != want["continuum/profile"]:
            warnings.append(f"{node['name']} ({k8s}): continuum/profile={after.get('continuum/profile', '(none)')}, "
                            f"scenario {want['continuum/profile']} (the agents size nodes by profile)")
        cpus = topology.node_profile(scenario, node)["cpus"]
        if info["cpus"] is not None and info["cpus"] != cpus:
            warnings.append(f"{node['name']} ({k8s}): node has {info['cpus']} CPUs, scenario says {cpus} "
                            "(no limits are applied on real nodes: set topology.tier_profiles / nodes to the "
                            "real values so the agents size nodes right)")
        if not info["ready"]:
            warnings.append(f"{node['name']} ({k8s}): node is not Ready")
    return out, changes, errors, warnings


# --- netem (optional) ---------------------------------------------------------------

def netem_specs(scenario, node_map, cluster):
    """{k8s node: ["<peer ip>:<delay ms>:<jitter ms>:<loss %>:<rate mbit>", ...]} as in infra/main.tf
    (each end delays its egress by rtt/2)."""
    ip = {n["name"]: n["ip"] for n in cluster}
    out = {k8s: [] for k8s in node_map.values()}
    for link in topology.links(scenario):
        a, b = node_map.get(link["a"]), node_map.get(link["b"])
        if not a or not b:
            continue
        if not ip.get(a) or not ip.get(b):
            raise InfraError(f"netem: no InternalIP for {a if not ip.get(a) else b}")
        half = link["rtt_ms"] / 2
        half = int(half) if float(half).is_integer() else half
        for src, dst in ((a, b), (b, a)):
            out[src].append(f"{ip[dst]}:{half}:{link['jitter_ms']}:{link['loss_pct']}:{link.get('rate_mbit', 0)}")
    return out


# Runs in the host network namespace of each mapped node. One prio band per peer
# (at most 16 bands; scenarios have 2-16 workers), plus a last untouched band.
NETEM_SCRIPT = r"""#!/bin/bash
set -euo pipefail
specs=$(cat "/specs/${NODE_NAME}" 2>/dev/null || true)
[ -n "${specs}" ] || { echo "no peers for ${NODE_NAME}"; exec sleep infinity; }
set -- ${specs}
dev=$(ip -o route get "${1%%:*}" | sed -n 's/.* dev \([^ ]*\).*/\1/p')
echo "${dev}" > /tmp/dev
cleanup() { tc qdisc del dev "${dev}" root 2>/dev/null || true; exit 0; }
trap cleanup TERM INT
bands=$(( $# + 1 ))
map=""; for _ in $(seq 1 16); do map+="$(( bands - 1 )) "; done
tc qdisc del dev "${dev}" root 2>/dev/null || true
tc qdisc add dev "${dev}" root handle 1: prio bands "${bands}" priomap ${map}
i=0
for spec in "$@"; do
  i=$(( i + 1 ))
  IFS=: read -r ip delay jitter loss rate <<< "${spec}"
  extra=()
  if [ -n "${rate:-}" ] && [ "${rate}" != 0 ]; then extra=(rate "${rate}mbit" limit 10000); fi
  tc qdisc add dev "${dev}" parent "1:${i}" handle "$(( i * 10 )):" netem delay "${delay}ms" "${jitter}ms" loss "${loss}%" "${extra[@]}"
  tc filter add dev "${dev}" protocol ip parent 1: prio 1 u32 match ip dst "${ip}/32" flowid "1:${i}"
done
tc qdisc show dev "${dev}"
sleep infinity & wait $!
"""


def netem_docs(scenario, specs):
    """Namespace, ConfigMap (script + per-node specs) and the DaemonSet (hostNetwork, NET_ADMIN)."""
    meta = {"labels": {"macon/scenario": scenario["name"], "app": NETEM_NAME}}
    data = {"netem.sh": NETEM_SCRIPT}
    data.update({k8s: " ".join(s) for k8s, s in specs.items()})
    return [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": dict(meta, name=NETEM_NS)},
        {"apiVersion": "v1", "kind": "ConfigMap", "metadata": dict(meta, name=NETEM_NAME, namespace=NETEM_NS),
         "data": data},
        {"apiVersion": "apps/v1", "kind": "DaemonSet",
         "metadata": dict(meta, name=NETEM_NAME, namespace=NETEM_NS),
         "spec": {
             "selector": {"matchLabels": {"app": NETEM_NAME}},
             "template": {
                 "metadata": {"labels": {"app": NETEM_NAME},
                              # a new spec rolls the pods, which re-apply the rules
                              "annotations": {"macon/netem-hash": hashlib.sha256(
                                  json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]}},
                 "spec": {
                     "hostNetwork": True,
                     "terminationGracePeriodSeconds": 10,
                     "affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {
                         "nodeSelectorTerms": [{"matchExpressions": [
                             {"key": "kubernetes.io/hostname", "operator": "In",
                              "values": sorted(specs)}]}]}}},
                     "tolerations": [{"operator": "Exists"}],
                     "containers": [{
                         "name": "netem", "image": NETEM_IMAGE,
                         "command": ["/bin/bash", "/conf/netem.sh"],
                         "env": [{"name": "NODE_NAME", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}}],
                         "securityContext": {"capabilities": {"add": ["NET_ADMIN"]}},
                         "lifecycle": {"preStop": {"exec": {"command": [
                             "/bin/sh", "-c", "tc qdisc del dev $(cat /tmp/dev) root || true"]}}},
                         "volumeMounts": [{"name": "conf", "mountPath": "/conf"},
                                          {"name": "conf", "mountPath": "/specs"}],
                     }],
                     "volumes": [{"name": "conf", "configMap": {"name": NETEM_NAME}}],
                 }}}},
    ]


# --- labels -----------------------------------------------------------------------

def _label(kube, k8s, diff, scenario, previous, log):
    """Apply label changes and record the added keys in an annotation (for `down`)."""
    added = sorted((set(previous) | {k for k, v in diff.items() if v is not None})
                   - {k for k, v in diff.items() if v is None})
    args = [f"{k}={v}" if v is not None else f"{k}-" for k, v in sorted(diff.items())]
    log(f"    label node {k8s} {' '.join(args)}")
    if kube.dry_run:
        return
    kube.run(["label", "node", k8s, "--overwrite"] + args)
    kube.run(["annotate", "node", k8s, "--overwrite", f"{ANNOTATION}={','.join(added)}",
              f"{ANNOTATION_SCENARIO}={scenario['name']}"])


def _unlabel(kube, node, log):
    keys = [k for k in node["annotations"].get(ANNOTATION, "").split(",") if k]
    if not keys:
        return False
    log(f"    unlabel node {node['name']} {' '.join(keys)}")
    if not kube.dry_run:
        kube.run(["label", "node", node["name"]] + [f"{k}-" for k in keys])
        kube.run(["annotate", "node", node["name"], f"{ANNOTATION}-", f"{ANNOTATION_SCENARIO}-"])
    return True


# --- backend interface -------------------------------------------------------------

def _incluster():
    import importlib
    return importlib.import_module("macon.infra.incluster")


def plan(scenario, log=print, kube=None):
    """What `up` would do (lines). Reads the cluster if it answers; changes nothing."""
    cfg = config(scenario)
    kube = _kube(cfg, kube, log)
    lines = [f"backend existing: kubeconfig {cfg['kubeconfig']}",
             f"management plane: collector {cfg['collector']}, prometheus {cfg['prometheus_url']}"]
    if not os.path.isfile(cfg["kubeconfig"]):
        lines.append(f"kubeconfig {cfg['kubeconfig']} not found")
        return _out(lines, log)
    if not kube.reachable():
        lines.append("cluster not reachable with that kubeconfig: nothing else can be checked")
        return _out(lines, log)
    cluster = _cluster_nodes(kube)
    node_map, changes, errors, warnings = mapping(scenario, cfg, cluster)
    for n in scenario["nodes"]:
        lines.append(f"  {n['name']:<9} -> {node_map.get(n['name'], '(not mapped)')}")
    for k8s, diff in changes.items():
        lines.append(f"would label {k8s}: " + " ".join(f"{k}={v}" if v is not None else f"{k}-"
                                                         for k, v in sorted(diff.items())))
    lines += [f"ERROR {e}" for e in errors] + [f"warning {w}" for w in warnings]
    lines.append("would apply the OTel agents (one per node) and netprobe (macon.infra.incluster)")
    if cfg["emulate_latency"]:
        lines.append(f"would apply netem on {len(node_map)} nodes (DaemonSet {NETEM_NS}/{NETEM_NAME}, hostNetwork, "
                     "NET_ADMIN) with the scenario link profiles")
    else:
        lines.append("no netem (real network); no CPU limits (real hardware)")
    return _out(lines, log)


def _out(lines, log):
    for line in lines:
        log(f"    {line}")
    return lines


def up(scenario, yes=False, log=print, kube=None):
    """Check, map (label with yes), install the measurement layer. Returns the kubeconfig path."""
    log("--- cluster (existing)")
    cfg = config(scenario)
    kube = _kube(cfg, kube, log)
    if not os.path.isfile(cfg["kubeconfig"]):
        raise InfraError(f"infra.kubeconfig: {cfg['kubeconfig']} not found")
    if not kube.reachable():
        raise RuntimeError(f"the cluster does not answer with {cfg['kubeconfig']} (kubectl get nodes failed)")
    cluster = _cluster_nodes(kube)
    node_map, changes, errors, warnings = mapping(scenario, cfg, cluster)
    for w in warnings:
        log(f"    warning: {w}")
    if errors:
        raise InfraError("the cluster does not match the scenario:\n  " + "\n  ".join(errors))
    for n in scenario["nodes"]:
        log(f"    {n['name']:<9} -> {node_map[n['name']]}")
    if (changes or cfg["emulate_latency"]) and not yes:
        what = []
        if changes:
            what.append(f"label {len(changes)} node(s)")
        if cfg["emulate_latency"]:
            what.append("apply netem on the nodes")
        raise RuntimeError(f"node change needed ({', '.join(what)}): re-run with --yes to apply it "
                           "(or `macon plan` to preview)")
    by_name = {n["name"]: n for n in cluster}
    for k8s, diff in changes.items():
        previous = [k for k in by_name[k8s]["annotations"].get(ANNOTATION, "").split(",") if k]
        _label(kube, k8s, diff, scenario, previous, log)
    _incluster().apply(scenario, kube, collector_endpoint=cfg["collector"], log=log)
    if cfg["emulate_latency"]:
        log("    netem (emulate_latency: true): hostNetwork + NET_ADMIN DaemonSet")
        kube.apply(netem_docs(scenario, netem_specs(scenario, node_map, cluster)))
        if not kube.dry_run:
            kube.run(["-n", NETEM_NS, "rollout", "status", f"ds/{NETEM_NAME}", "--timeout=180s"])
    else:
        delete_netem(kube, log)
    return cfg["kubeconfig"]


def delete_netem(kube, log=print):
    """Remove the netem DaemonSet if present (its preStop hook removes the tc rules)."""
    if kube.run(["-n", NETEM_NS, "get", "ds", NETEM_NAME], check=False).returncode != 0:
        return False
    log(f"    delete netem ({NETEM_NS})")
    if not kube.dry_run:
        kube.run(["delete", "namespace", NETEM_NS, "--ignore-not-found", "--wait=true"])
    return True


def measurement_docs(scenario):
    """What incluster.apply creates, by name, for a fallback delete (k8s/base manifests).
    The namespace observability is left: it may predate MACON."""
    ns = "observability"
    docs = [{"apiVersion": "apps/v1", "kind": "DaemonSet", "metadata": {"name": f"otel-agent-{n['name']}",
                                                                        "namespace": ns}}
            for n in scenario["nodes"]]
    docs += [{"apiVersion": "apps/v1", "kind": "DaemonSet", "metadata": {"name": "netprobe", "namespace": ns}},
             {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "otel-agent-config", "namespace": ns}},
             {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "otel-agent", "namespace": ns}},
             {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRoleBinding",
              "metadata": {"name": "otel-agent"}},
             {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole", "metadata": {"name": "otel-agent"}}]
    return docs


def down(scenario, log=print, kube=None):
    """Remove netem, the measurement layer and the labels `up` added. Never the cluster."""
    log("--- cluster (existing): remove what macon added; the cluster stays")
    cfg = config(scenario)
    kube = _kube(cfg, kube, log)
    if not os.path.isfile(cfg["kubeconfig"]) or not kube.reachable():
        log("    cluster not reachable: nothing to remove")
        return
    delete_netem(kube, log)
    inc = _incluster()
    remove = getattr(inc, "delete", None) or getattr(inc, "remove", None)
    if remove:
        remove(scenario, kube, log=log)
    else:
        kube.delete(measurement_docs(scenario))
    for node in _cluster_nodes(kube):
        _unlabel(kube, node, log)


def status(scenario, log=print, kube=None):
    """{"backend", "kubeconfig", "reachable", "nodes": {logical: k8s or None}, "errors", "warnings", "netem"}."""
    cfg = config(scenario)
    kube = _kube(cfg, kube, log)
    out = {"backend": BACKEND, "kubeconfig": cfg["kubeconfig"], "collector": cfg["collector"],
           "prometheus_url": cfg["prometheus_url"], "reachable": False,
           "nodes": {n["name"]: None for n in scenario["nodes"]}, "errors": [], "warnings": [], "netem": False}
    if not os.path.isfile(cfg["kubeconfig"]) or not kube.reachable():
        log(f"    existing cluster: not reachable with {cfg['kubeconfig']}")
        return out
    out["reachable"] = True
    # Status reports the labels as they are: what `up` would still change is in plan()
    node_map, _, errors, warnings = mapping(scenario, dict(cfg, label_nodes=False, nodes=None),
                                            _cluster_nodes(kube))
    out["nodes"].update(node_map)
    out["errors"], out["warnings"] = errors, warnings
    out["netem"] = kube.run(["-n", NETEM_NS, "get", "ds", NETEM_NAME], check=False).returncode == 0
    mapped = sum(1 for v in out["nodes"].values() if v)
    log(f"    existing cluster: reachable, {mapped}/{len(out['nodes'])} nodes mapped, "
        f"netem {'on' if out['netem'] else 'off'}, {len(errors)} error(s)")
    for e in errors:
        log(f"      {e}")
    return out
