"""k3d backend: the emulated edge/fog/cloud continuum (what infra/main.tf did).

One k3s server (tainted, system pods pinned to it) plus one k3d agent per
logical node on the shared Docker network, in worker order (edges first:
nodes[i] is container k3d-<cluster>-agent-i). Per node: continuum/* labels and
CPU / memory limits on the node container (Docker cgroups). Per link: tc netem
inside each node's network namespace (prio qdisc, one band per peer, delay
rtt/2 per direction, jitter, loss, rate). Then the netprobe image and the
measurement layer (macon/infra/incluster.py).

Incremental like Terraform: plan() compares the scenario with the live cluster
(k3d containers, node labels, `docker inspect` limits, `tc` rules, `kubectl
diff`) and with infra/.generated/state-<cluster>.json (what was last applied),
and up() does only what differs. Only a change of the node set (count or names)
or of the Docker network recreates the cluster, and only with yes=True; limits,
labels and link profiles are updated in place.
"""
import concurrent.futures
import hashlib
import json
import os
import re
import shlex
import socket
import subprocess
import tempfile
import time
from datetime import datetime, timezone

from macon import images, proc, topology
from macon.infra import defaults, incluster
from macon.kube import Kube
from macon import paths as _paths

GENERATED = _paths.workspace() / "infra" / ".generated"
NETPROBE_DIR = _paths.resource("tools", "netprobe")
NETPROBE_INPUTS = ("probe.py", "Dockerfile", "requirements.txt")
NETPROBE_IMAGE = "netprobe:dev"
SYSTEM_DEPLOYMENTS = ("coredns", "local-path-provisioner", "metrics-server")
CP = "node-role.kubernetes.io/control-plane"
LABEL_KEYS = ("continuum/name", "continuum/tier", "continuum/profile", "continuum/type", "continuum/parent")
MIB = 1024 * 1024
NETEM_LIMIT = 10000          # packets queued when a link has a rate (a burst is delayed, not tail-dropped)


# --- names and paths -----------------------------------------------------------

def settings(scenario):
    """(cluster name, Docker network, collector endpoint) of a scenario's k3d infra."""
    inf = scenario.get("infra") or {}
    return (inf.get("cluster_name") or defaults.CLUSTER_NAME, inf.get("docker_network") or defaults.DOCKER_NETWORK,
            inf.get("collector") or defaults.K3D_COLLECTOR)


def paths(cluster):
    return {"config": GENERATED / f"k3d-{cluster}.yaml",
            "kubeconfig": GENERATED / f"kubeconfig-{cluster}.yaml",
            "state": GENERATED / f"state-{cluster}.json"}


def agent_container(cluster, i):
    return f"k3d-{cluster}-agent-{i}"


def server_container(cluster):
    return f"k3d-{cluster}-server-0"


def _fmt(x):
    """Numbers as Terraform printed them: 5 (not 5.0), 2.5, 0.05."""
    x = float(x)
    return str(int(x)) if x.is_integer() else repr(x)


# --- desired state (pure) ------------------------------------------------------

# kubelet disk thresholds. The defaults evict pods below 15 % free image space and
# delete unused images above 85 % disk use: on a small disk (a 29 GB VM, 80 % used)
# a run evicted netprobe and deleted its image, imported with `k3d image import`
# (pullPolicy Never), so the new pod could not start (ErrImageNeverPull). Here a
# node acts only when the disk is almost full; `macon doctor` warns about free space.
KUBELET_DISK_ARGS = (
    "--kubelet-arg=eviction-hard=imagefs.available<2%,nodefs.available<2%",
    "--kubelet-arg=image-gc-high-threshold=98",
    "--kubelet-arg=image-gc-low-threshold=95",
)


def k3d_config(cluster, network, agents):
    """The k3d config file (the one infra/main.tf wrote, plus the kubelet disk
    thresholds since v0.10.5; a change here applies to new clusters only)."""
    disk = "".join(f'      - arg: "{a}"\n        nodeFilters: ["server:*", "agent:*"]\n' for a in KUBELET_DISK_ARGS)
    return (
        "apiVersion: k3d.io/v1alpha5\n"
        "kind: Simple\n"
        "metadata:\n"
        f"  name: {cluster}\n"
        "servers: 1\n"
        f"agents: {agents}\n"
        f"network: {network}\n"
        "options:\n"
        "  k3s:\n"
        "    extraArgs:\n"
        "      - arg: --disable=traefik\n"
        "        nodeFilters: [\"server:*\"]\n"
        + disk
    )


def node_labels(worker):
    """continuum/* labels of a worker (no continuum/parent when it has none)."""
    out = {"continuum/name": worker["name"], "continuum/tier": worker["tier"],
           "continuum/profile": worker["profile"], "continuum/type": "sim"}
    if worker["parent"]:
        out["continuum/parent"] = worker["parent"]
    return out


def netem_specs(scenario, cluster):
    """{node container: [{"peer", "delay_ms", "jitter_ms", "loss_pct", "rate_mbit"}]}.

    Same order and values as infra/main.tf: for each node, every link it is part
    of, in link order (pairs i < j in worker order); delay = rtt_ms / 2.
    """
    container = {n["name"]: agent_container(cluster, i) for i, n in enumerate(scenario["nodes"])}
    out = {c: [] for c in container.values()}
    for name, c in container.items():
        for link in topology.links(scenario):
            if name not in (link["a"], link["b"]):
                continue
            peer = link["b"] if link["a"] == name else link["a"]
            out[c].append({"peer": container[peer], "delay_ms": link["rtt_ms"] / 2, "jitter_ms": link["jitter_ms"],
                           "loss_pct": link["loss_pct"], "rate_mbit": link["rate_mbit"]})
    return out


def spec_string(spec):
    """peer:delay_ms:jitter_ms:loss_pct:rate_mbit, the argument format of scripts/netem-apply.sh."""
    return ":".join([spec["peer"]] + [_fmt(spec[k]) for k in ("delay_ms", "jitter_ms", "loss_pct", "rate_mbit")])


def netem_commands(specs, ip_of):
    """tc commands (argument lists, after `tc qdisc del dev eth0 root`) of one node.

    Port of scripts/netem-apply.sh: a prio root with one band per peer plus a last
    band (everything else, untouched) that the priomap sends all traffic to;
    per peer a netem child (delay, jitter, loss, optional rate with a longer
    queue) and a u32 filter on the peer's IP.
    """
    bands = len(specs) + 1
    cmds = [["qdisc", "add", "dev", "eth0", "root", "handle", "1:", "prio", "bands", str(bands), "priomap"]
            + [str(bands - 1)] * 16]
    for i, s in enumerate(specs, 1):
        netem = ["netem", "delay", f"{_fmt(s['delay_ms'])}ms", f"{_fmt(s['jitter_ms'])}ms",
                 "loss", f"{_fmt(s['loss_pct'])}%"]
        if s["rate_mbit"] and float(s["rate_mbit"]) != 0:
            netem += ["rate", f"{_fmt(s['rate_mbit'])}mbit", "limit", str(NETEM_LIMIT)]
        cmds.append(["qdisc", "add", "dev", "eth0", "parent", f"1:{i}", "handle", f"{i * 10}:"] + netem)
        cmds.append(["filter", "add", "dev", "eth0", "protocol", "ip", "parent", "1:", "prio", "1", "u32",
                     "match", "ip", "dst", f"{ip_of[s['peer']]}/32", "flowid", f"1:{i}"])
    return cmds


def netprobe_digest():
    h = hashlib.sha256()
    for f in NETPROBE_INPUTS:
        h.update(f.encode() + b"\0" + (NETPROBE_DIR / f).read_bytes())
    return h.hexdigest()


def desired(scenario):
    cluster, network, collector = settings(scenario)
    workers = []
    for i, w in enumerate(topology.workers(scenario)):
        workers.append({"container": agent_container(cluster, i), "name": w["name"], "tier": w["tier"],
                        "profile": w["profile"], "cpus": w["cpus"], "memory_mb": int(w["memory"][:-1]),
                        "parent": w["parent"]})
    config = k3d_config(cluster, network, len(workers))
    return {"cluster": cluster, "network": network, "collector": collector, "config": config,
            "config_sha": hashlib.sha256(config.encode()).hexdigest(), "workers": workers,
            "netem": netem_specs(scenario, cluster), "netprobe_sha": netprobe_digest(),
            "images_source": images.source(scenario),
            "ram_mb": topology.ram_mb(scenario), "ram_budget_mb": scenario["topology"]["ram_budget_mb"]}


def check_preconditions(want):
    n = len(want["workers"])
    if not defaults.MIN_WORKERS <= n <= defaults.MAX_WORKERS:
        raise RuntimeError(f"the cluster needs between {defaults.MIN_WORKERS} and {defaults.MAX_WORKERS} workers "
                           f"(tc prio supports at most 16 bands, one per peer); got {n}")
    if want["ram_mb"] > want["ram_budget_mb"]:
        raise RuntimeError(f"worker memory ceilings add up to {want['ram_mb']} MB, above ram_budget_mb "
                           f"({want['ram_budget_mb']} MB): lower the node counts or raise the budget "
                           "(make cluster-up RAM_BUDGET_MB=...)")


# --- tc output -----------------------------------------------------------------

_TIME = re.compile(r"^([0-9.]+)(us|ms|s)$")
_RATE = re.compile(r"^([0-9.]+)([KMGT]?)bit$")


def _ms(tok):
    m = _TIME.match(tok)
    if not m:
        return None
    return float(m.group(1)) * {"us": 1e-3, "ms": 1.0, "s": 1e3}[m.group(2)]


def _mbit(tok):
    m = _RATE.match(tok)
    if not m:
        return None
    return float(m.group(1)) * {"": 1e-6, "K": 1e-3, "M": 1.0, "G": 1e3, "T": 1e6}[m.group(2)]


def parse_tc(qdiscs, filters):
    """Parse `tc qdisc show dev eth0` and `tc filter show dev eth0`.

    Returns {"bands": int | None, "priomap": [int], "netem": {band: {"delay_ms",
    "jitter_ms", "loss_pct", "rate_mbit", "limit"}}, "filters": {peer ip: band}};
    bands None = no prio root (no netem rules, e.g. after a restart).
    """
    out = {"bands": None, "priomap": [], "netem": {}, "filters": {}}
    for line in qdiscs.splitlines():
        tok = line.split()
        if len(tok) < 3 or tok[0] != "qdisc":
            continue
        if tok[1] == "prio" and "root" in tok and "bands" in tok:
            out["bands"] = int(tok[tok.index("bands") + 1])
            if "priomap" in tok:
                out["priomap"] = [int(x) for x in tok[tok.index("priomap") + 1:] if x.isdigit()]
        elif tok[1] == "netem" and "parent" in tok:
            parent = tok[tok.index("parent") + 1]
            if not parent.startswith("1:"):
                continue
            q = {"delay_ms": 0.0, "jitter_ms": 0.0, "loss_pct": 0.0, "rate_mbit": 0.0, "limit": None}
            for i, t in enumerate(tok):
                nxt = tok[i + 1] if i + 1 < len(tok) else ""
                if t == "delay" and _ms(nxt) is not None:
                    q["delay_ms"] = _ms(nxt)
                    after = tok[i + 2] if i + 2 < len(tok) else ""
                    if _ms(after) is not None:
                        q["jitter_ms"] = _ms(after)
                elif t == "loss" and nxt.endswith("%"):
                    q["loss_pct"] = float(nxt[:-1])
                elif t == "rate" and _mbit(nxt) is not None:
                    q["rate_mbit"] = _mbit(nxt)
                elif t == "limit" and nxt.isdigit():
                    q["limit"] = int(nxt)
            out["netem"][int(parent[2:])] = q
    flow = None
    for line in filters.splitlines():
        m = re.search(r"flowid 1:([0-9]+)", line)
        if m:
            flow = int(m.group(1))
            continue
        m = re.match(r"^\s*match ([0-9a-f]{8})/ffffffff at 16", line)
        if m and flow is not None:
            out["filters"][socket.inet_ntoa(bytes.fromhex(m.group(1)))] = flow
            flow = None
    return out


def _close(a, b):
    return abs(float(a) - float(b)) <= max(1e-3, 1e-3 * abs(float(b)))


def netem_diff(specs, ip_of, live):
    """Why the live tc rules of a node differ from specs (empty list = they match)."""
    if live is None:
        return ["tc rules could not be read"]
    if live["bands"] is None:
        return ["no netem rules (lost when the node container restarted?)"]
    if live["bands"] != len(specs) + 1:
        return [f"{live['bands'] - 1} peer bands live, {len(specs)} wanted"]
    diffs = []
    if live["priomap"] and set(live["priomap"]) != {len(specs)}:
        diffs.append("priomap does not send unlisted traffic to the last band")
    for s in specs:
        ip = ip_of.get(s["peer"])
        band = live["filters"].get(ip) if ip else None
        if band is None:
            diffs.append(f"no filter for {s['peer']} ({ip or 'no IP'})")
            continue
        q = live["netem"].get(band)
        if q is None:
            diffs.append(f"no netem qdisc for {s['peer']} (band {band})")
            continue
        for k in ("delay_ms", "jitter_ms", "loss_pct", "rate_mbit"):
            if not _close(q[k], s[k] or 0):
                diffs.append(f"{s['peer']}: {k} live {_fmt(q[k])} -> {_fmt(s[k] or 0)}")
        if s["rate_mbit"] and q["limit"] not in (None, NETEM_LIMIT):
            diffs.append(f"{s['peer']}: queue limit live {q['limit']} -> {NETEM_LIMIT}")
    return diffs


# --- commands (side effects isolated here) -------------------------------------

def _run(argv, check=True, input=None, capture=True):
    """capture=False streams the output only with `macon -v` (macon/proc.py); quiet,
    a failure shows the output's last lines."""
    stream = not capture and proc.verbose()
    if not capture and not stream:
        from macon import progress
        with progress.activity(*progress.describe(argv)):
            p = subprocess.run(argv, input=input, text=True, capture_output=True)
    else:
        p = subprocess.run(argv, input=input, text=True, capture_output=not stream)
    if check and p.returncode != 0:
        if not capture and not stream:
            proc.show_tail(argv, p.returncode, (p.stdout or "") + (p.stderr or ""))
        err = (p.stderr or p.stdout or "").strip().splitlines()
        raise RuntimeError(f"{' '.join(argv[:4])} failed: {err[-1] if err else p.returncode}")
    return p


def _helper(node, script, check=True):
    """Run a shell script with tc inside the network namespace of a node container.

    The script is an argument (no stdin: `docker run -i` with piped input proved unreliable).
    """
    return _run(["docker", "run", "--rm", "--network", f"container:{node}", "--cap-add", "NET_ADMIN",
                 defaults.NETEM_IMAGE, "sh", "-c", script], check=check)


def netem_script(specs, ip_of):
    """Shell script of one node: start clean, then every tc command (stops at the first error)."""
    lines = ["tc qdisc del dev eth0 root 2>/dev/null || true", "set -e"]
    lines += [shlex.join(["tc"] + c) for c in netem_commands(specs, ip_of)]
    return "\n".join(lines) + "\n"


def read_tc(node):
    p = _helper(node, "tc qdisc show dev eth0; echo @@FILTERS@@; tc filter show dev eth0", check=False)
    if p.returncode != 0 or "@@FILTERS@@" not in p.stdout:
        return None
    q, f = p.stdout.split("@@FILTERS@@", 1)
    return parse_tc(q, f)


def apply_netem(node, specs, ip_of, attempts=3):
    """Replace the tc rules of a node (one helper container) and read them back."""
    script = netem_script(specs, ip_of)
    for i in range(attempts):
        _helper(node, script)
        diffs = netem_diff(specs, ip_of, read_tc(node))
        if not diffs:
            return
        time.sleep(2)
    raise RuntimeError(f"{node}: tc rules differ right after applying them: {'; '.join(diffs)}")


def cluster_exists(cluster):
    p = _run(["k3d", "cluster", "list", "-o", "json"], check=False)
    if p.returncode != 0:
        raise RuntimeError(f"k3d cluster list failed: {(p.stderr or '').strip()}")
    return any(c.get("name") == cluster for c in json.loads(p.stdout or "[]"))


def containers(cluster):
    """{container name: {"role", "running", "id", "cpus", "memory_mb", "memory_swap_mb", "networks": {net: ip}}}."""
    p = _run(["docker", "ps", "-a", "--filter", f"label=k3d.cluster={cluster}", "--format", "{{.Names}}"])
    names = sorted(p.stdout.split())
    if not names:
        return {}
    out = {}
    for it in json.loads(_run(["docker", "inspect"] + names).stdout):
        hc = it["HostConfig"]
        out[it["Name"].lstrip("/")] = {
            "role": it["Config"]["Labels"].get("k3d.role", ""),
            "running": bool(it["State"].get("Running")),
            "id": it["Id"],
            "cpus": (hc.get("NanoCpus") or 0) / 1e9,
            "memory_mb": (hc.get("Memory") or 0) / MIB,
            "memory_swap_mb": (hc.get("MemorySwap") or 0) / MIB,
            "networks": {k: v.get("IPAddress", "") for k, v in (it["NetworkSettings"].get("Networks") or {}).items()},
        }
    return out


def network_exists(network):
    return _run(["docker", "network", "inspect", network], check=False).returncode == 0


def _k3d_kubeconfig(cluster):
    return _run(["k3d", "kubeconfig", "get", cluster]).stdout


def _write_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def write_kubeconfig(cluster):
    p = paths(cluster)["kubeconfig"]
    text = _k3d_kubeconfig(cluster)
    if "clusters:" not in text:
        raise RuntimeError(f"k3d kubeconfig get {cluster} returned no kubeconfig")
    _write_private(p, text)
    return p


def read_state(cluster):
    try:
        return json.loads(paths(cluster)["state"].read_text())
    except (OSError, ValueError):
        return None


def write_state(want, server_id):
    state = {"cluster": want["cluster"], "cluster_id": server_id, "network": want["network"],
             "config_sha": want["config_sha"], "collector": want["collector"],
             "workers": want["workers"],
             "netem": {c: [spec_string(s) for s in specs] for c, specs in want["netem"].items()},
             "netprobe_sha": want["netprobe_sha"],
             "applied": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    p = paths(want["cluster"])["state"]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=1) + "\n")


# --- live observation (read-only) ----------------------------------------------

def _nodes_json(kube):
    return {it["metadata"]["name"]: it for it in json.loads(kube.run(["get", "nodes", "-o", "json"]).stdout)["items"]}


def _system_pods_pinned(kube):
    p = kube.run(["-n", "kube-system", "get", "deployments", "-o", "json"], check=False)
    items = {it["metadata"]["name"]: it for it in json.loads(p.stdout).get("items", [])} if p.returncode == 0 else {}
    out = {}
    for d in SYSTEM_DEPLOYMENTS:
        spec = items.get(d, {}).get("spec", {}).get("template", {}).get("spec", {})
        out[d] = (spec.get("nodeSelector", {}).get(CP) == "true"
                  and any(t.get("key") == CP and t.get("effect") == "NoSchedule" for t in spec.get("tolerations", [])))
    return out


def _tainted(node):
    return any(t.get("key") == CP and t.get("value") == "true" and t.get("effect") == "NoSchedule"
               for t in (node or {}).get("spec", {}).get("taints", []) or [])


def observe(scenario, want=None):
    """Live state of the scenario's k3d cluster (read-only; at most a temporary kubeconfig)."""
    want = want or desired(scenario)
    cluster, network = want["cluster"], want["network"]
    live = {"exists": cluster_exists(cluster), "containers": {}, "running": False}
    if not live["exists"]:
        return live
    cs = containers(cluster)
    live["containers"] = cs
    live["agents"] = sorted((c for c, v in cs.items() if v["role"] == "agent"),
                            key=lambda s: int(s.rsplit("-", 1)[1]))
    server = cs.get(server_container(cluster))
    live["server_id"] = server["id"] if server else None
    live["network_ok"] = bool(server) and network in server["networks"]
    live["stopped"] = sorted(c for c, v in cs.items() if not v["running"])
    live["running"] = not live["stopped"]
    if not live["running"]:
        return live
    live["ips"] = {c: v["networks"].get(network, "") for c, v in cs.items()}

    kc = paths(cluster)["kubeconfig"]
    kube = Kube(kubeconfig=str(kc), log=lambda *a: None)
    live["kubeconfig_ok"] = kc.exists() and kube.reachable()
    tmp = None
    try:
        if not live["kubeconfig_ok"]:
            fd, tmp = tempfile.mkstemp(prefix=f"kubeconfig-{cluster}-", suffix=".yaml")
            with os.fdopen(fd, "w") as f:
                f.write(_k3d_kubeconfig(cluster))
            kube = Kube(kubeconfig=tmp, log=lambda *a: None)
            if not kube.reachable():
                raise RuntimeError(f"the API of cluster {cluster} is not reachable")
        nodes = _nodes_json(kube)
        live["labels"] = {c: {k: v for k, v in nodes[c]["metadata"].get("labels", {}).items() if k in LABEL_KEYS}
                          for c in live["agents"] if c in nodes}
        live["tainted"] = _tainted(nodes.get(server_container(cluster)))
        live["system_pods"] = _system_pods_pinned(kube)
        live["incluster_differs"] = incluster.differs(scenario, kube, want["collector"])
    finally:
        if tmp:
            os.unlink(tmp)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        live["tc"] = dict(zip(live["agents"], ex.map(read_tc, live["agents"])))
    return live


# --- decisions (pure) ----------------------------------------------------------

def _act(kind, text, node=None):
    return {"kind": kind, "text": text, "node": node}


def _describe(names):
    return ", ".join(names) if names else "none"


def decide(want, state, live):
    """Actions that bring the live cluster to `want` (list of {"kind", "text", "node"}).

    kinds: create, recreate, start, kubeconfig, taint, system-pods, labels, limits,
    netem, incluster, netprobe. create / recreate / start come alone (up re-plans).
    """
    cluster = want["cluster"]
    n = len(want["workers"])
    if not live["exists"]:
        return [_act("create", f"create cluster {cluster}: 1 server + {n} workers on network {want['network']} "
                               f"({_describe([w['name'] for w in want['workers']])}), then limits, labels, "
                               f"netem on {sum(len(s) for s in want['netem'].values()) // 2} links, "
                               "netprobe and OTel agents")]
    wanted = [w["container"] for w in want["workers"]]
    reasons = []
    if live["agents"] != wanted:
        reasons.append(f"{len(live['agents'])} workers live, {n} in the scenario")
    if not live.get("network_ok", True):
        reasons.append(f"the cluster is not on network {want['network']}")
    if live["running"] and not reasons:
        names = {c: lab.get("continuum/name") for c, lab in live.get("labels", {}).items()}
        renamed = [f"{c} {names.get(c) or 'unlabelled'} -> {w['name']}" for c, w in
                   ((w["container"], w) for w in want["workers"]) if names.get(c) not in (None, w["name"])]
        if renamed:
            reasons.append("node names change: " + "; ".join(renamed))
    if reasons:
        return [_act("recreate", f"recreate cluster {cluster} ({'; '.join(reasons)}): deletes it with everything "
                                 "deployed on it, then creates it as above (needs --yes)")]
    if not live["running"]:
        return [_act("start", f"start cluster {cluster} (stopped: {_describe(live['stopped'])}); "
                              "then the plan is computed again (netem rules are lost on a restart)")]

    acts = []
    if not live.get("kubeconfig_ok", True):
        acts.append(_act("kubeconfig", f"write {_paths.display(paths(cluster)['kubeconfig'])} (missing or stale)"))
    if not live["tainted"]:
        acts.append(_act("taint", f"taint {server_container(cluster)} {CP}=true:NoSchedule"))
    loose = [d for d, ok in live["system_pods"].items() if not ok]
    if loose:
        acts.append(_act("system-pods", f"pin system pods to the control plane: {', '.join(loose)}"))
    states_ok = bool(state) and state.get("cluster_id") == live.get("server_id")
    for w in want["workers"]:
        c = w["container"]
        have = live["labels"].get(c)
        if have is None:
            acts.append(_act("labels", f"{w['name']} ({c}): node not registered yet; label it", c))
        else:
            labs = node_labels(w)
            ch = [f"{k.split('/')[1]} {have.get(k, '-')} -> {labs.get(k, '-')}"
                  for k in LABEL_KEYS if have.get(k) != labs.get(k)]
            if ch:
                acts.append(_act("labels", f"{w['name']} ({c}): labels {', '.join(ch)}", c))
        ct = live["containers"][c]
        lim = []
        if not _close(ct["cpus"], w["cpus"]):
            lim.append(f"cpus {_fmt(ct['cpus']) if ct['cpus'] else 'unlimited'} -> {_fmt(w['cpus'])}")
        if not _close(ct["memory_mb"], w["memory_mb"]) or not _close(ct["memory_swap_mb"], w["memory_mb"]):
            have_mem = f"{_fmt(ct['memory_mb'])} MB" if ct["memory_mb"] else "unlimited"
            lim.append(f"memory {have_mem} -> {w['memory_mb']} MB")
        if lim:
            acts.append(_act("limits", f"{w['name']} ({c}): limits {', '.join(lim)}", c))
        diffs = netem_diff(want["netem"][c], live["ips"], live["tc"].get(c))
        if diffs:
            more = f" (+{len(diffs) - 3} more)" if len(diffs) > 3 else ""
            acts.append(_act("netem", f"{w['name']} ({c}): netem on {len(want['netem'][c])} links: "
                                      f"{'; '.join(diffs[:3])}{more}", c))
    if not states_ok or state.get("netprobe_sha") != want["netprobe_sha"]:
        why = "no record of a build for this cluster" if not states_ok else "tools/netprobe changed"
        how = (f"build {NETPROBE_IMAGE}, k3d image import, restart ds/netprobe" if want.get("images_source", "local")
               == "local" else "netprobe from the registry (images.source registry), apply ds/netprobe")
        acts.append(_act("netprobe", f"{how} ({why})"))
    if live["incluster_differs"]:
        acts.append(_act("incluster", f"apply the measurement layer ({n} OTel agent DaemonSets, netprobe): "
                                      "live objects differ (kubectl diff)"))
    return acts


# --- interface -------------------------------------------------------------------

def plan(scenario, log=print):
    """Human-readable changes that up() would make (no side effects)."""
    want = desired(scenario)
    check_preconditions(want)
    if not network_exists(want["network"]):
        return [f"Docker network {want['network']} not found: start the management plane first (make up)"]
    acts = decide(want, read_state(want["cluster"]), observe(scenario, want))
    return [a["text"] for a in acts]


def _wait_nodes(kube, names, timeout_s=180):
    deadline = time.monotonic() + timeout_s
    while True:
        p = kube.run(["get", "nodes", "-o", "name"], check=False)
        have = {line.split("/", 1)[1] for line in p.stdout.split()} if p.returncode == 0 else set()
        missing = [x for x in names if x not in have]
        if not missing:
            return
        if time.monotonic() > deadline:
            raise RuntimeError(f"nodes not registered after {timeout_s}s: {', '.join(missing)}")
        time.sleep(2)


def _pin_system_pods(kube, log):
    patch = json.dumps({"spec": {"template": {"spec": {
        "nodeSelector": {CP: "true"},
        "tolerations": [{"key": CP, "operator": "Exists", "effect": "NoSchedule"}]}}}})
    for d in SYSTEM_DEPLOYMENTS:
        for _ in range(60):          # wait (up to ~2 min) for k3s to create the deployment
            if kube.run(["-n", "kube-system", "get", "deployment", d], check=False).returncode == 0:
                break
            time.sleep(2)
        log(f"    pin deployment/{d} to the control plane")
        kube.run(["-n", "kube-system", "patch", "deployment", d, "--type", "merge", "-p", patch])


def _label(kube, w, live_labels):
    labs = node_labels(w)
    args = [f"{k}={v}" for k, v in labs.items()]
    args += [f"{k}-" for k in LABEL_KEYS if k not in labs and k in (live_labels or {})]
    kube.run(["label", "node", w["container"], *args, "--overwrite"])


def up(scenario, yes=False, log=print):
    """Create / update the cluster to match the scenario; returns the kubeconfig path."""
    want = desired(scenario)
    check_preconditions(want)
    cluster = want["cluster"]
    p = paths(cluster)
    if not network_exists(want["network"]):
        raise RuntimeError(f"Docker network {want['network']} not found: start the management plane first (make up)")
    live = observe(scenario, want)
    acts = decide(want, read_state(cluster), live)
    kinds = {a["kind"] for a in acts}
    if "start" in kinds:
        log(f"--- k3d cluster start {cluster}")
        _run(["k3d", "cluster", "start", cluster], capture=False)
        live = observe(scenario, want)
        acts = decide(want, read_state(cluster), live)
        kinds = {a["kind"] for a in acts}
    if not acts:
        log(f"cluster {cluster}: no changes")
        return str(p["kubeconfig"])
    for a in acts:
        log(f"  - {a['text']}")
    full = bool(kinds & {"create", "recreate"})
    if "recreate" in kinds:
        if not yes:
            raise RuntimeError(f"recreating cluster {cluster} deletes everything on it: re-run with --yes")
        log(f"--- k3d cluster delete {cluster}")
        _run(["k3d", "cluster", "delete", cluster], capture=False)
        p["state"].unlink(missing_ok=True)
    if full:
        p["config"].parent.mkdir(parents=True, exist_ok=True)
        p["config"].write_text(want["config"])
        log(f"--- k3d cluster create {cluster} ({len(want['workers'])} workers; takes 1-3 min)")
        _run(["k3d", "cluster", "create", "--config", str(p["config"])], capture=False)
    if full or "kubeconfig" in kinds:
        write_kubeconfig(cluster)
        log(f"    kubeconfig: {p['kubeconfig']}")
    kube = Kube(kubeconfig=str(p["kubeconfig"]), log=log)
    by_node = {}
    for a in acts:
        by_node.setdefault(a["node"], set()).add(a["kind"])

    if full or "taint" in kinds:
        log("--- control plane taint")
        kube.run(["taint", "node", server_container(cluster), f"{CP}=true:NoSchedule", "--overwrite"])
    if full or "system-pods" in kinds:
        log("--- system pods on the control plane")
        _pin_system_pods(kube, log)

    todo = [w for w in want["workers"] if full or by_node.get(w["container"], set()) & {"labels", "limits"}]
    if todo:
        log("--- worker limits and labels")
        _wait_nodes(kube, [w["container"] for w in todo])
    for w in todo:
        k = by_node.get(w["container"], set())
        if full or "limits" in k:
            log(f"    {w['name']}: --cpus {_fmt(w['cpus'])} --memory {w['memory_mb']}m")
            _run(["docker", "update", "--cpus", _fmt(w["cpus"]), "--memory", f"{w['memory_mb']}m",
                  "--memory-swap", f"{w['memory_mb']}m", w["container"]])
        if full or "labels" in k:
            log(f"    {w['name']}: labels")
            _label(kube, w, (live.get("labels") or {}).get(w["container"]) if not full else None)

    netem_nodes = [w["container"] for w in want["workers"] if full or "netem" in by_node.get(w["container"], set())]
    if netem_nodes:
        log(f"--- netem on {len(netem_nodes)} nodes")
        _apply_netem_nodes(want, netem_nodes, log)

    rebuilt = False
    if full or "netprobe" in kinds:
        log("--- netprobe image")
        rebuilt = bool(images.ensure(scenario, ["netprobe"], log=log, runner=_run, quiet=True))
    if full or kinds & {"incluster", "netprobe"}:
        log("--- measurement layer (OTel agents, netprobe)")
        incluster.apply(scenario, kube, want["collector"], log=log, restart=rebuilt)

    server = containers(cluster).get(server_container(cluster))
    write_state(want, server["id"] if server else None)
    log(f"cluster {cluster}: up to date (kubeconfig {p['kubeconfig']})")
    return str(p["kubeconfig"])


def _apply_netem_nodes(want, nodes, log):
    cs = containers(want["cluster"])
    ip_of = {c: v["networks"].get(want["network"], "") for c, v in cs.items()}
    missing = [c for c in nodes for s in want["netem"][c] if not ip_of.get(s["peer"])]
    if missing:
        raise RuntimeError(f"no IP on {want['network']} for some peers of {', '.join(sorted(set(missing)))}")
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {c: ex.submit(apply_netem, c, want["netem"][c], ip_of) for c in nodes}
        for c, f in futs.items():
            f.result()
            log(f"    {c}: {len(want['netem'][c])} links")


def netem(scenario, dry_run=False, log=print):
    """Re-apply the tc rules where they are missing or differ (after a Docker / host restart).

    Refuses when anything else differs (node set, labels, limits): then the
    scenario is not the cluster's (same FOG/EDGE_PER_FOG/CLOUD as cluster-up?).
    Returns the node containers that were (dry run: would be) re-applied.
    """
    want = desired(scenario)
    live = observe(scenario, want)
    acts = decide(want, read_state(want["cluster"]), live)
    other = [a for a in acts if a["kind"] in ("create", "recreate", "start", "labels", "limits")]
    if other:
        raise RuntimeError("the cluster differs from the scenario in more than netem (is the topology the "
                           "cluster's? same FOG/EDGE_PER_FOG/CLOUD as cluster-up):\n  "
                           + "\n  ".join(a["text"] for a in other))
    nodes = [a["node"] for a in acts if a["kind"] == "netem"]
    if not nodes:
        log("netem: every node has its rules")
        return []
    for a in acts:
        if a["kind"] == "netem":
            log(f"  - {a['text']}")
    if dry_run:
        log(f"netem: would re-apply on {len(nodes)} nodes (dry run)")
        return nodes
    _apply_netem_nodes(want, nodes, log)
    return nodes


def down(scenario, log=print):
    cluster = settings(scenario)[0]
    p = paths(cluster)
    if not cluster_exists(cluster):
        log(f"cluster {cluster}: not found, nothing to delete")
    else:
        log(f"--- k3d cluster delete {cluster}")
        _run(["k3d", "cluster", "delete", cluster], capture=False)
    p["state"].unlink(missing_ok=True)
    p["config"].unlink(missing_ok=True)


def status(scenario, log=print):
    want = desired(scenario)
    cluster = want["cluster"]
    out = {"backend": "k3d", "cluster": cluster, "kubeconfig": str(paths(cluster)["kubeconfig"]),
           "network": want["network"], "exists": False, "running": False, "nodes": {}, "pending": []}
    live = observe(scenario, want)
    out["exists"], out["running"] = live["exists"], live["running"]
    if live["exists"] and live["running"]:
        for w in want["workers"]:
            c = w["container"]
            ct = live["containers"].get(c)
            out["nodes"][w["name"]] = {
                "container": c, "labels": live["labels"].get(c),
                "cpus": ct["cpus"] if ct else None, "memory_mb": ct["memory_mb"] if ct else None,
                "netem": "ok" if c in live["tc"] and not netem_diff(want["netem"][c], live["ips"], live["tc"][c])
                else "differs"}
    out["pending"] = [a["text"] for a in decide(want, read_state(cluster), live)]
    log(f"cluster {cluster} (k3d): {'running' if out['running'] else 'exists, stopped' if out['exists'] else 'absent'}")
    for name, v in out["nodes"].items():
        log(f"  {name:<9} {v['container']:<28} cpus {_fmt(v['cpus'] or 0)} mem {_fmt(v['memory_mb'] or 0)} MB "
            f"netem {v['netem']}")
    log("pending: " + ("none" if not out["pending"] else ""))
    for t in out["pending"]:
        log(f"  - {t}")
    return out
