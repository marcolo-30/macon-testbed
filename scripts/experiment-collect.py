#!/usr/bin/env python3
"""Stage 3 of an experiment: complete results/<RUN>/manifest.json and export the
Prometheus time series of the experiment window to results/<RUN>/series.csv.

Window = load start - PRE_S .. load end + POST_S (from load.json). If the end
of the window is still in the future, wait for it (recovery after the load).

Usage: make experiment-collect RUN=exp001 [PRE_S=30] [POST_S=60]
"""
import csv
import datetime as dt
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
PROM = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
KUBECONFIG = os.path.join(ROOT, "infra", ".generated", "kubeconfig-continuum.yaml")
STEP_S = 5   # = Prometheus scrape interval
RATE_WINDOW = "15s"   # >= 3 scrapes; same window as agent/metrics.conf

# name -> (PromQL, labels kept as columns). Same definitions the agent uses.
QUERIES = {
    # App-level p95 (all nodes together): the per-node series of the origin keeps
    # its old slow requests for one rate window after a migration.
    "app_p95_ms_all": ("histogram_quantile(0.95, sum by (le) "
                       "(rate(app_request_duration_seconds_bucket[%(win)s]))) * 1000", []),
    "app_p95_ms": ("histogram_quantile(0.95, sum by (le, continuum_node) "
                   "(rate(app_request_duration_seconds_bucket[%(win)s]))) * 1000", ["continuum_node"]),
    "app_p50_ms": ("histogram_quantile(0.50, sum by (le, continuum_node) "
                   "(rate(app_request_duration_seconds_bucket[%(win)s]))) * 1000", ["continuum_node"]),
    "app_rps": ("sum by (continuum_node) (rate(app_requests_total[%(win)s]))", ["continuum_node"]),
    "app_error_rps": ('sum by (continuum_node) (rate(app_requests_total{http_status_code!~"2.."}[%(win)s]))',
                      ["continuum_node"]),
    "node_cpu_cores": ("k8s_node_cpu_utilization_ratio", ["continuum_node"]),
    "node_mem_bytes": ("k8s_node_memory_working_set_bytes", ["continuum_node"]),
    "app_placement": ("max by (continuum_node) (macon_app_placement{run_id=\"%(run)s\"})",
                      ["continuum_node"]),
    "link_rtt_ms": ("histogram_quantile(0.5, sum by (le, continuum_node, peer_node) "
                    "(rate(netprobe_rtt_seconds_bucket[1m]))) * 1000", ["continuum_node", "peer_node"]),
}


def fail(msg):
    sys.exit(f"ABORTED: {msg}")


def parse_utc(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="seconds")


def prom_range(query, start, end):
    params = urllib.parse.urlencode({"query": query, "start": start, "end": end, "step": STEP_S})
    with urllib.request.urlopen(f"{PROM}/api/v1/query_range?{params}", timeout=30) as r:
        body = json.load(r)
    if body.get("status") != "success":
        raise RuntimeError(body)
    return body["data"]["result"]


def run(*cmd):
    out = subprocess.run(cmd, capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else None


def kubectl_json(*args):
    out = run("kubectl", "--kubeconfig", KUBECONFIG, *args, "-o", "json")
    return json.loads(out) if out else None


def nodes_info():
    """Logical nodes with their labels and the cgroup limits really applied by Docker."""
    data = kubectl_json("get", "nodes")
    nodes = {}
    for n in (data or {}).get("items", []):
        labels = n["metadata"].get("labels", {})
        name = labels.get("continuum/name")
        if not name:
            continue
        k8s_name = n["metadata"]["name"]
        limits = run("docker", "inspect", k8s_name, "--format",
                     "{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}")
        cpus, mem = (limits or "0 0").split()
        nodes[name] = {
            "k8s_name": k8s_name,
            "tier": labels.get("continuum/tier"),
            "profile": labels.get("continuum/profile"),
            "parent": labels.get("continuum/parent"),
            "cpu_limit_cores": int(cpus) / 1e9,
            "mem_limit_bytes": int(mem),
            "kubelet": n["status"]["nodeInfo"]["kubeletVersion"],
        }
    return nodes


def versions():
    pods = kubectl_json("-n", "apps", "get", "pods", "-l", "app=qos-app")
    app_image = None
    for p in (pods or {}).get("items", []):
        for c in p.get("status", {}).get("containerStatuses", []):
            app_image = c.get("imageID")
    agent_image = run("docker", "compose", "--profile", "agent", "images", "agent", "--format", "json")
    agent_id = None
    if agent_image:
        try:
            entries = json.loads(agent_image)
            entries = entries if isinstance(entries, list) else [entries]
            agent_id = entries[0].get("ID")
        except (ValueError, IndexError):
            pass
    return {
        "qos_app_image": app_image,
        "agent_image_id": agent_id,
        "k3d": run("k3d", "version"),
        "kubectl_client": run("kubectl", "version", "--client", "-o", "json") and
        json.loads(run("kubectl", "version", "--client", "-o", "json"))["clientVersion"]["gitVersion"],
    }


def host_info():
    mem_kb = None
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("MemTotal:"):
                mem_kb = int(line.split()[1])
    with open("/proc/loadavg") as f:
        load = f.read().split()[:3]
    return {"cpus": os.cpu_count(), "mem_total_bytes": mem_kb * 1024 if mem_kb else None,
            "kernel": platform.release(), "loadavg_1_5_15_at_collect": [float(x) for x in load]}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    run_id = os.environ.get("RUN", "")
    pre = int(os.environ.get("PRE_S", "30"))
    post = int(os.environ.get("POST_S", "60"))
    out_dir = os.path.join(ROOT, "results", run_id)
    if not run_id or not os.path.isdir(out_dir):
        fail(f"results/{run_id} not found: run experiment-prepare and load-run with RUN={run_id}")
    manifest_path = os.path.join(out_dir, "manifest.json")
    load_path = os.path.join(out_dir, "load.json")
    for p in (manifest_path, load_path):
        if not os.path.exists(p):
            fail(f"{os.path.relpath(p, ROOT)} missing")
    manifest = json.load(open(manifest_path))
    load = json.load(open(load_path))
    if not load.get("started_utc") or not load.get("finished_utc"):
        fail("load.json has no start/end times")

    start = parse_utc(load["started_utc"]).timestamp() - pre
    end = parse_utc(load["finished_utc"]).timestamp() + post
    wait = end + STEP_S - time.time()
    if wait > 0:
        print(f"--- waiting {wait:.0f}s for the end of the window (POST_S={post})")
        time.sleep(wait)

    print(f"--- series {iso(start)} -> {iso(end)} (step {STEP_S}s)")
    rows, counts = [], {}
    for name, (query, label_cols) in QUERIES.items():
        query = query % {"run": run_id, "win": RATE_WINDOW}
        result = prom_range(query, start, end)
        counts[name] = len(result)
        for series in result:
            labels = series["metric"]
            for ts, value in series["values"]:
                v = float(value)
                rows.append({
                    "time_utc": iso(float(ts)), "unix": float(ts), "metric": name,
                    "continuum_node": labels.get("continuum_node", ""),
                    "peer_node": labels.get("peer_node", "") if "peer_node" in label_cols else "",
                    "value": "" if v != v else round(v, 6),   # NaN -> empty
                })
    if not rows:
        fail("Prometheus returned no data for the window")
    series_path = os.path.join(out_dir, "series.csv")
    with open(series_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["time_utc", "unix", "metric", "continuum_node",
                                          "peer_node", "value"])
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["metric"], r["continuum_node"],
                                                r["peer_node"], r["unix"])))
    print("    " + ", ".join(f"{k}={v}" for k, v in counts.items()) + " series")

    manifest.update({
        "collected_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "window": {"start_utc": iso(start), "end_utc": iso(end), "pre_s": pre, "post_s": post,
                   "step_s": STEP_S},
        "load": load,
        "rate_window": RATE_WINDOW,
        "queries": {k: q % {"run": run_id, "win": RATE_WINDOW} for k, (q, _) in QUERIES.items()},
        "nodes": nodes_info(),
        "versions": versions(),
        "host": host_info(),
    })
    files = sorted(f for f in os.listdir(out_dir) if f != "manifest.json")
    manifest["files"] = {f: sha256(os.path.join(out_dir, f)) for f in files}
    json.dump(manifest, open(manifest_path, "w"), indent=1)
    print(f"--- manifest.json complete: {len(manifest['nodes'])} nodes, files: {', '.join(files)}")


if __name__ == "__main__":
    main()
