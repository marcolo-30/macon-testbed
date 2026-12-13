"""`macon status`: what the testbed is doing right now, from any terminal (read-only).

    cd ~/macon-ws && macon status

One screen: the management plane, the cluster's nodes, load jobs (running for how
long, k6's last line), pods that are not healthy, agents, and the latest run in
results/. Answers "is it stuck?" without setting up kubectl by hand.
"""
import json
import os
import subprocess
import time
from pathlib import Path

from macon import kube as kube_mod, leftovers, paths, progress

SKIP_NS = ("kube-system", "kube-public", "kube-node-lease")


def _ago(epoch):
    return progress.fmt(time.time() - epoch)


def management(run=subprocess.run):
    p = run(["docker", "ps", "--filter", "label=com.docker.compose.project=macon",
             "--format", "{{.Names}}\t{{.Status}}"], capture_output=True, text=True)
    if p.returncode != 0:
        return "docker not reachable"
    rows = [line.split("\t", 1) for line in p.stdout.splitlines() if "\t" in line]
    if not rows:
        return "not running (`macon stack up`)"
    bad = [n for n, s in rows if not s.startswith("Up")]
    return f"{len(rows) - len(bad)}/{len(rows)} containers up" + (f"; not up: {', '.join(bad)}" if bad else "")


def latest_run(results):
    """(name, manifest) of the newest run directory, or None."""
    if not results.is_dir():
        return None
    runs = [d for d in results.iterdir() if (d / "manifest.json").is_file()]
    if not runs:
        return None
    d = max(runs, key=lambda x: (x / "manifest.json").stat().st_mtime)
    try:
        return d.name, json.loads((d / "manifest.json").read_text())
    except (OSError, ValueError):
        return d.name, {}


def report(kube, out=print, run=subprocess.run, results=None):
    out(f"management plane: {management(run)}")
    if not kube.reachable():
        out("cluster: not reachable (`macon stack up`; from your workspace, e.g. cd ~/macon-ws)")
        return 1
    nodes = json.loads(kube.run(["get", "nodes", "-o", "json"]).stdout)["items"]
    ready = [n for n in nodes if any(c["type"] == "Ready" and c["status"] == "True"
                                     for c in n["status"].get("conditions", []))]
    pressure = sorted({c["type"] for n in nodes for c in n["status"].get("conditions", [])
                       if c["type"].endswith("Pressure") and c["status"] == "True"})
    out(f"cluster: {len(ready)}/{len(nodes)} nodes Ready"
        + (f"; {', '.join(pressure)} on some node (`macon doctor`: disk / memory)" if pressure else ""))

    jobs = json.loads(kube.run(["get", "jobs", "-A", "-o", "json"]).stdout)["items"]
    active = [j for j in jobs if (j.get("status") or {}).get("active")]
    if not active:
        out("load: no load job running")
    for j in active:
        ns, name = j["metadata"]["namespace"], j["metadata"]["name"]
        started, why = kube.job_started(ns, name)
        if started is None:
            out(f"load: {ns}/{name} not running yet ({why}); created {progress.fmt(time.time() - kube_mod._epoch(j['metadata']['creationTimestamp']))} ago")
            continue
        last = kube.run(["-n", ns, "logs", f"job/{name}", "--tail=1"], check=False).stdout.strip()
        out(f"load: {ns}/{name} running for {_ago(started)}" + (f"\n      k6: {last[:150]}" if last else ""))

    pods = json.loads(kube.run(["get", "pods", "-A", "-o", "json"]).stdout)["items"]
    bad = leftovers.pod_problems(pods)
    agents = [p for p in pods if p["metadata"]["namespace"] == leftovers.AGENTS_NS]
    up = [p for p in agents if (p.get("status") or {}).get("phase") == "Running"]
    out(f"agents: {len(up)}/{len(agents)} pods running" if agents else "agents: none deployed")
    if bad:
        out("problems:")
        for it in bad:
            out(f"  {leftovers.describe(it)}")
    else:
        out("problems: none (every pod running or finished)")

    lr = latest_run(results or paths.workspace() / "results")
    if lr:
        name, m = lr
        st = m.get("status", "?")
        t = (m.get("times") or {}).get("start", {})
        when = f", started {t.get('utc')}" if isinstance(t, dict) and t.get("utc") else ""
        out(f"latest run: {name} ({st}{when})")
    return 0


def main():
    kc = os.environ.get("KUBECONFIG") or str(paths.workspace() / "infra" / ".generated" / "kubeconfig-continuum.yaml")
    if not Path(kc).is_file():
        print(f"no kubeconfig at {kc}: run macon from your workspace (e.g. cd ~/macon-ws)")
    return report(kube_mod.Kube(kubeconfig=kc))
