"""What earlier runs or other scenarios left in the cluster, and how to remove it.

`macon up` removes these leftovers with --yes and refuses without it. `macon run`
refuses to start while they are there. `macon selftest` lists them, and with
--clean removes them. Leftovers are, for a scenario S:

- app namespaces of other scenarios: app-* namespaces that S does not define,
  or namespaces labelled macon/scenario with another name. They hold pods on
  the same nodes, and those pods take CPU and memory from S's apps;
- the legacy QoS app of `make apps-up` (namespace apps);
- agent Deployments of other scenarios in macon-agents;
- load Jobs that are still running. A k6 Job from an interrupted run keeps
  loading its app;
- pods that cannot start (CrashLoopBackOff, ErrImageNeverPull, ...). These are
  only reported, not removed: the cause has to be fixed.
"""
import json
import subprocess

AGENTS_NS = "macon-agents"
LEGACY_NS = "apps"
SYSTEM_NS = ("kube-system", "kube-public", "kube-node-lease", "default")
BAD_WAITING = ("CrashLoopBackOff", "ErrImageNeverPull", "ErrImagePull", "ImagePullBackOff",
               "CreateContainerConfigError", "InvalidImageName", "RunContainerError")


def _items(kube, args):
    p = kube.run(["get"] + list(args) + ["-o", "json"], check=False)
    if p.returncode != 0 or not p.stdout.strip():
        return []
    return json.loads(p.stdout).get("items", [])


def analyse(scenario, namespaces, agent_deployments, jobs, pods):
    """Leftovers from the kubectl JSON items (no side effects).

    Returns [{"kind", "namespace", "name", "why", "removable"}]."""
    mine = {a["namespace"] for a in scenario.get("apps", [])}
    out = []
    foreign_ns = set()
    for ns in namespaces:
        meta = ns["metadata"]
        name, labels = meta["name"], meta.get("labels") or {}
        if name in mine or name in SYSTEM_NS:
            continue
        owner = labels.get("macon/scenario")
        if name == LEGACY_NS:
            why = "legacy QoS app of `make apps-up` (`make apps-down` removes it)"
        elif name.startswith("app-") or (owner and name != AGENTS_NS):
            why = f"app of scenario {owner}" if owner else "app namespace that this scenario does not define"
        else:
            continue
        foreign_ns.add(name)
        out.append({"kind": "Namespace", "namespace": None, "name": name, "why": why, "removable": True})
    for d in agent_deployments:
        meta = d["metadata"]
        owner = (meta.get("labels") or {}).get("macon/scenario")
        if owner == scenario["name"]:
            continue                      # its own agents: `macon up` deploys them, a run replaces them
        why = f"agent of scenario {owner}" if owner else "agent of an unknown scenario"
        out.append({"kind": "Deployment", "namespace": AGENTS_NS, "name": meta["name"], "why": why,
                    "removable": True})
    for j in jobs:
        meta = j["metadata"]
        if meta.get("namespace") in foreign_ns or meta.get("namespace") in SYSTEM_NS:
            continue
        if (j.get("status") or {}).get("active"):
            out.append({"kind": "Job", "namespace": meta["namespace"], "name": meta["name"],
                        "why": "load job still running (an interrupted run?)", "removable": True})
    out += pod_problems([p for p in pods if p["metadata"].get("namespace") not in foreign_ns])
    return out


def pod_problems(pods):
    """Pods that cannot start (BAD_WAITING), outside the system namespaces."""
    out = []
    for p in pods:
        meta = p["metadata"]
        if meta.get("namespace") in SYSTEM_NS:
            continue
        spec_images = {c.get("name"): c.get("image") for c in (p.get("spec") or {}).get("containers") or []}
        for cs in (p.get("status") or {}).get("containerStatuses") or []:
            reason = ((cs.get("state") or {}).get("waiting") or {}).get("reason")
            if reason in BAD_WAITING:
                out.append({"kind": "Pod", "namespace": meta["namespace"], "name": meta["name"],
                            "why": f"container {cs.get('name')}: {reason}", "removable": False,
                            "reason": reason, "image": spec_images.get(cs.get("name")) or cs.get("image")})
                break
    return out


def repair_never_pull(items, scenario, kube, log=print, run=None, have_image=None):
    """Pods that cannot start because a locally built image (imagePullPolicy Never,
    `k3d image import`) is missing on their node, e.g. deleted by the kubelet when
    the disk was nearly full: import the image again (rebuilding it from its
    context when the host lost it too) and delete the pod so it is recreated.
    k3d only. Returns the items repaired."""
    from macon import images, proc
    run = run or proc.run
    infra = scenario.get("infra") or {"backend": "k3d"}
    if infra.get("backend", "k3d") != "k3d":
        return []
    cluster = infra.get("cluster_name") or "continuum"
    have_image = have_image or (lambda img: subprocess.run(["docker", "image", "inspect", img],
                                                           capture_output=True).returncode == 0)
    local = {e["local"]: e for e in images.load_lock().values()}
    done, imported = [], set()
    for it in items:
        if it.get("reason") != "ErrImageNeverPull" or not it.get("image"):
            continue
        img = it["image"]
        if img not in imported:
            if have_image(img):
                log(f"    k3d image import {img} -c {cluster}")
                run(["k3d", "image", "import", img, "-c", cluster])
            elif img in local:
                e = local[img]
                log(f"    {img} is not on this host either: build and import it")
                images.build_local(img, e["context"], cluster, e.get("dockerfile"), runner=run, quiet=True)
            else:
                log(f"    {img}: not on this host and not a macon image; rebuild it (`macon up`)")
                continue
            imported.add(img)
        kube.run(["-n", it["namespace"], "delete", "pod", it["name"], "--wait=false"])
        done.append(it)
    return done


def find(scenario, kube):
    """Leftovers in the live cluster (read-only)."""
    return analyse(scenario,
                   _items(kube, ["namespaces"]),
                   _items(kube, ["deployments", "-n", AGENTS_NS]),
                   _items(kube, ["jobs", "-A"]),
                   _items(kube, ["pods", "-A"]))


def describe(item):
    where = f"{item['namespace']}/" if item["namespace"] else ""
    return f"{item['kind']} {where}{item['name']}: {item['why']}"


def remove(items, kube, log=print):
    """Delete the removable leftovers (namespaces last: deleting one waits for its pods)."""
    order = {"Job": 0, "Deployment": 1, "Namespace": 2}
    for it in sorted((i for i in items if i["removable"]), key=lambda i: order.get(i["kind"], 3)):
        log(f"    delete {describe(it)}")
        if kube.dry_run:
            continue
        if it["kind"] == "Namespace":
            kube.delete_namespace(it["name"])
        else:
            kube.run(["delete", it["kind"].lower(), it["name"], "-n", it["namespace"],
                      "--ignore-not-found", "--wait=true"])


def handle(scenario, kube, yes=False, log=print):
    """For `macon up`: remove the leftovers with --yes, else refuse and list them."""
    items = [i for i in find(scenario, kube) if i["removable"]]
    if not items:
        return []
    log("--- leftovers of earlier runs / other scenarios")
    for it in items:
        log(f"    {describe(it)}")
    if not yes:
        raise RuntimeError("the cluster holds leftovers of earlier runs or other scenarios (listed above), "
                           "which would compete with this scenario for CPU and memory: re-run with --yes "
                           "to remove them, or `macon down <their scenario>`")
    remove(items, kube, log)
    return items
