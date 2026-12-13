"""Download the images a series of runs will use into the k3d nodes, before the
first run, with a progress bar.

Without it, the first run on a fresh machine waits for downloads in the middle of
the experiment: the load job's pod waited ~9 min for its image (the kubelet pulls
one image at a time), so the load started late; and an app that migrates to a node
without its image adds the download to its recovery time.

What: the load jobs' images (on the control-plane nodes, where they run) and the
images of the deployed apps and agents that come from a registry (on every worker,
since a migration can move them anywhere). Images imported with `k3d image import`
(imagePullPolicy Never) are already on every node. An image already on a node is
skipped (crictl inspecti), so the step costs seconds once done.

k3d backend only: its nodes are Docker containers (`docker exec <node> crictl pull`).
"""
import concurrent.futures
import json
import subprocess

from macon import plugins, progress
from macon.kube import docs_of

AGENTS_NS = "macon-agents"
POD_KINDS = ("Deployment", "StatefulSet", "DaemonSet", "Job", "Pod")
CP_LABEL = "node-role.kubernetes.io/control-plane"


def pod_spec(doc):
    if doc.get("kind") == "Pod":
        return doc.get("spec") or {}
    return ((doc.get("spec") or {}).get("template") or {}).get("spec") or {}


def images_of(docs):
    """[(image, on_control_plane)] of the pod templates, skipping imagePullPolicy Never."""
    out = []
    for d in docs:
        if d.get("kind") not in POD_KINDS:
            continue
        spec = pod_spec(d)
        cp = CP_LABEL in (spec.get("nodeSelector") or {})
        for c in (spec.get("initContainers") or []) + (spec.get("containers") or []):
            if c.get("image") and c.get("imagePullPolicy") != "Never":
                out.append((c["image"], cp))
    return out


def wanted(scenario, kube, seed, run_id, log=lambda *_: None):
    """{"server": {images}, "agent": {images}}: what each kind of node needs."""
    need = {"server": set(), "agent": set()}
    docs = []
    for app in scenario["apps"]:
        mod = plugins.app_module(app["type"], log)
        if mod is not None and hasattr(mod, "load_job"):
            docs += docs_of(mod.load_job(app, scenario, seed, run_id))
    namespaces = sorted({a["namespace"] for a in scenario["apps"]} | {AGENTS_NS})
    for ns in namespaces:
        p = kube.run(["-n", ns, "get", "deployments,statefulsets", "-o", "json"], check=False)
        if p.returncode == 0:
            docs += json.loads(p.stdout).get("items", [])
    for image, cp in images_of(docs):
        need["server" if cp else "agent"].add(image)
    return need


def node_containers(cluster, run=subprocess.run):
    """{"server": [...], "agent": [...]} k3d node containers of the cluster."""
    p = run(["docker", "ps", "--filter", f"label=k3d.cluster={cluster}",
             "--format", '{{.Names}} {{.Label "k3d.role"}}'], capture_output=True, text=True)
    nodes = {"server": [], "agent": []}
    for line in (p.stdout or "").splitlines():
        name, _, role = line.partition(" ")
        if role in nodes:
            nodes[role].append(name)
    return nodes


def missing(pairs, run=subprocess.run):
    """The (node, image) pairs whose image is not on the node yet."""
    def absent(pair):
        node, image = pair
        p = run(["docker", "exec", node, "crictl", "inspecti", "-q", image], capture_output=True, text=True)
        return p.returncode != 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        return [pr for pr, gone in zip(pairs, ex.map(absent, pairs)) if gone]


def short(image):
    """grafana/k6@sha256:3d8e... -> grafana/k6"""
    return image.split("@")[0]


def prepull(scenario, kube, seed, run_id, log=print, run=subprocess.run, workers=4):
    infra = scenario.get("infra") or {"backend": "k3d"}
    if infra.get("backend", "k3d") != "k3d" or kube.dry_run:
        return []
    cluster = infra.get("cluster_name") or "continuum"
    need = wanted(scenario, kube, seed, run_id, log)
    nodes = node_containers(cluster, run)
    pairs = [(n, img) for role in ("server", "agent") for n in nodes[role] for img in sorted(need[role])]
    todo = missing(pairs, run)
    n_images = len({img for _, img in pairs})
    if not todo:
        log(f"--- images: the {n_images} image(s) the runs use are on every node")
        return []
    log(f"--- images: downloading {len({i for _, i in todo})} image(s) into {len({n for n, _ in todo})} node(s) "
        "before the runs, so the load and the migrations do not wait for them")
    count = progress.Count("images", len(todo))
    failed = []

    def pull(pair):
        node, image = pair
        p = run(["docker", "exec", node, "crictl", "pull", image], capture_output=True, text=True)
        return pair, p.returncode, (p.stderr or p.stdout or "").strip()

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            for (node, image), code, err in map(lambda f: f.result(), concurrent.futures.as_completed(
                    [ex.submit(pull, pr) for pr in todo])):
                count.step(f"{short(image)} on {node.replace(f'k3d-{cluster}-', '')}")
                if code != 0:
                    failed.append(f"{short(image)} on {node}: {err.splitlines()[-1] if err else code}")
    finally:
        count.close()
    if failed:
        raise RuntimeError("image download failed (check the network, then run again): " + "; ".join(failed))
    return todo
