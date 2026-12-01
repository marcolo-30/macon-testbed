#!/usr/bin/env python3
"""Export the raw Prometheus series of each run's time window, independent of the TSDB.

  LOG     batch log with lines "<run> <start ISO UTC> <end ISO UTC>" (e.g. results/onco-n10.log)
  OUT     index directory (e.g. results/onco-n10)
  PAD_S   seconds added before start and after end (default 60)
  SKIP_EXPORT=1  only rebuild the index (runs.csv / runs.md)
  GRAFANA_URL (default http://localhost:3000); DASHBOARD uid for the links (default continuum-onco)

Per run -> results/<run>/prom-export.json.gz: every series of the selected metrics
(raw samples at STEP s) with its labels. Index -> <OUT>/runs.csv and <OUT>/runs.md with
local times and Grafana links (dashboard and Explore) for each window.
"""
import csv
import datetime as dt
import gzip
import json
import os
import re
import sys
import urllib.parse
import urllib.request

PROM = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
GRAFANA = os.environ.get("GRAFANA_URL", "http://localhost:3000")
DASHBOARD = os.environ.get("DASHBOARD", "continuum-onco")
STEP = 5
SELECT = [
    '{__name__=~"onco_.*"}',
    '{__name__=~"macon_.*"}',
    '{__name__=~"k8s_node_cpu_utilization_ratio|k8s_node_memory_working_set_bytes|k8s_node_network_io_bytes_total"}',
    # links: median RTT instead of every histogram bucket
    'label_replace(histogram_quantile(0.5, sum by (le, continuum_node, peer_node) '
    '(rate(netprobe_rtt_seconds_bucket[1m]))) * 1000, "__name__", "netprobe_rtt_median_ms", "", "")',
]
EXPLORE = [("app QoS", "max(onco_app_qos)"),
           ("QoS terms", "max by (term) (onco_qos_term)"),
           ("analysis node", 'max by (continuum_node) (macon_app_placement{component="analysis"}) == 1'),
           ("e2e p95 (s)", "histogram_quantile(0.95, sum by (le) (rate(onco_e2e_duration_seconds_bucket[30s])))")]
LOCAL = dt.timezone(dt.timedelta(hours=-5), "America/Bogota")


def ts(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def query_range(expr, start, end):
    u = f"{PROM}/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": expr, "start": start, "end": end, "step": STEP})
    body = json.load(urllib.request.urlopen(u, timeout=60))
    if body.get("status") != "success":
        sys.exit(f"ABORTED: {expr}: {body}")
    return body["data"]["result"]


def explore_url(expr, t0_ms, t1_ms):
    panes = {"a": {"datasource": "prometheus",
                   "queries": [{"refId": "A", "expr": expr, "datasource": {"type": "prometheus", "uid": "prometheus"}}],
                   "range": {"from": str(t0_ms), "to": str(t1_ms)}}}
    return f"{GRAFANA}/explore?schemaVersion=1&orgId=1&panes=" + urllib.parse.quote(json.dumps(panes, separators=(",", ":")))


def main():
    log, out = os.environ.get("LOG"), os.environ.get("OUT")
    if not (log and out):
        sys.exit("ABORTED: set LOG and OUT")
    pad = int(os.environ.get("PAD_S", "60"))
    runs = []
    for line in open(log):
        m = re.fullmatch(r"(\S+) (\d{4}-\d\d-\d\dT\S+Z) (\d{4}-\d\d-\d\dT\S+Z)", line.strip())
        if m:
            runs.append(m.groups())
    if not runs:
        sys.exit(f"ABORTED: no run lines in {log}")
    os.makedirs(out, exist_ok=True)
    index = []
    for run, start, end in runs:
        t0, t1 = ts(start).timestamp() - pad, ts(end).timestamp() + pad
        series = []
        path = os.path.join("results", run, "prom-export.json.gz")
        for expr in ([] if os.environ.get("SKIP_EXPORT") else SELECT):
            for r in query_range(expr, t0, t1):
                series.append({"labels": r["metric"], "values": [[float(t), v] for t, v in r["values"]]})
        if not series and not os.environ.get("SKIP_EXPORT"):
            sys.exit(f"ABORTED: no series for {run}")
        if series:
            with gzip.open(path, "wt") as f:
                json.dump({"run_id": run, "start_utc": start, "end_utc": end, "pad_s": pad, "step_s": STEP,
                           "prometheus": PROM, "selectors": SELECT, "series": series}, f)
        t0_ms, t1_ms = int(t0 * 1000), int(t1 * 1000)
        row = {"run": run, "start_utc": start, "end_utc": end,
               "start_local": ts(start).astimezone(LOCAL).strftime("%Y-%m-%d %H:%M:%S"),
               "end_local": ts(end).astimezone(LOCAL).strftime("%Y-%m-%d %H:%M:%S"),
               "export": path,
               "grafana_dashboard": f"{GRAFANA}/d/{DASHBOARD}?orgId=1&from={t0_ms}&to={t1_ms}",
               "grafana_explore_qos": explore_url(EXPLORE[0][1], t0_ms, t1_ms)}
        row["_explore"] = [(name, explore_url(expr, t0_ms, t1_ms)) for name, expr in EXPLORE]
        index.append(row)
        if series:
            print(f"{run}: {len(series)} series -> {path} ({os.path.getsize(path) / 2**20:.1f} MiB)")

    cols = [c for c in index[0] if not c.startswith("_")]
    with open(os.path.join(out, "runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(index)
    with open(os.path.join(out, "runs.md"), "w") as f:
        f.write(f"# Runs in {log}\n\nTimes: America/Bogota (UTC-5). Windows padded by {pad} s. "
                f"Links assume Grafana at {GRAFANA} with this Prometheus data (live, or the snapshot restored).\n\n")
        f.write("| Run | Start | End | Dashboard | Explore |\n|---|---|---|---|---|\n")
        for r in index:
            links = " · ".join(f"[{n}]({u})" for n, u in r["_explore"])
            f.write(f"| {r['run']} | {r['start_local']} | {r['end_local']} | [open]({r['grafana_dashboard']}) | {links} |\n")
    print(f"--- {out}/runs.csv, {out}/runs.md")


if __name__ == "__main__":
    main()
