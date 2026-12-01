#!/usr/bin/env python3
"""Collect one onco-pipeline run from Prometheus -> results/<RUN>/onco-series.csv + onco-summary.json.

  RUN    run id (results/<RUN>/ must exist; events.jsonl from the agent)
  START  load start, ISO UTC;  END  load end + recovery, ISO UTC
  SITE   optional, a|b (v0.7, two sites): only that site's onco_* series, and
         the CPU of its fog (fog-2 for b) in column cpu_fog1 (name kept for plots)

Series every 5 s: app QoS and its terms, end-to-end p95, arrivals and completions
per minute, CPU of fog-1 and cloud-1, node of `analysis` (from the agent).
Draft for v0.5 (to be folded into make experiment).
"""
import csv
import datetime as dt
import json
import os
import re
import sys
import urllib.parse
import urllib.request

PROM = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
STEP = 5
SITE = os.environ.get("SITE", "")
FOG = {"": "fog-1", "a": "fog-1", "b": "fog-2"}


def site(expr):
    """Add site="<SITE>" to every onco_* selector (no change when SITE is unset)."""
    if not SITE:
        return expr
    return re.sub(r"\b(onco_\w+)(\{?)", lambda m: f'{m[1]}{{site="{SITE}"' + ("," if m[2] else "}"), expr)


def ts(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def query_range(expr, start, end):
    u = f"{PROM}/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": site(expr), "start": start, "end": end, "step": STEP})
    return json.load(urllib.request.urlopen(u, timeout=30))["data"]["result"]


def query(expr, at):
    u = f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": site(expr), "time": at})
    return json.load(urllib.request.urlopen(u, timeout=30))["data"]["result"]


def main():
    run, start, end = os.environ.get("RUN"), os.environ.get("START"), os.environ.get("END")
    if not (run and start and end):
        sys.exit("ABORTED: set RUN, START and END")
    if SITE not in FOG:
        sys.exit("ABORTED: SITE must be a, b or unset")
    run_dir = os.path.join("results", run)
    t0, t1 = ts(start), ts(end)
    series = {
        "qos": "max(onco_app_qos)",
        "e2e_p95_s": "histogram_quantile(0.95, sum by (le) (rate(onco_e2e_duration_seconds_bucket[30s])))",
        "arrivals_per_min": 'sum(rate(onco_studies_total{event="arrived"}[30s])) * 60',
        "completed_per_min": 'sum(rate(onco_studies_total{event="completed"}[30s])) * 60',
        "cpu_fog1": f'k8s_node_cpu_utilization_ratio{{continuum_node="{FOG[SITE]}"}}',
        "cpu_cloud1": 'k8s_node_cpu_utilization_ratio{continuum_node="cloud-1"}',
    }
    rows = {}
    for name, expr in series.items():
        for r in query_range(expr, t0 - 30, t1):
            for t, v in r["values"]:
                rows.setdefault(float(t), {})[name] = float(v)
    for r in query_range("max by (term) (onco_qos_term)", t0 - 30, t1):
        for t, v in r["values"]:
            rows.setdefault(float(t), {})["term_" + r["metric"]["term"]] = float(v)
    place = f'max by (continuum_node) (macon_app_placement{{component="analysis", run_id="{run}"}}) == 1'
    for r in query_range(place, t0 - 30, t1):
        for t, _ in r["values"]:
            rows.setdefault(float(t), {})["analysis_node"] = r["metric"]["continuum_node"]

    cols = ["t_s", "qos", "term_latency", "term_throughput", "term_backlog", "term_freshness",
            "e2e_p95_s", "arrivals_per_min", "completed_per_min", "cpu_fog1", "cpu_cloud1", "analysis_node"]
    with open(os.path.join(run_dir, "onco-series.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for t in sorted(rows):
            w.writerow({"t_s": round(t - t0, 1), **{c: rows[t].get(c, "") for c in cols[1:]}})

    window = f"{int(t1 - t0 + 30)}s"
    one = lambda expr: (lambda r: float(r[0]["value"][1]) if r else 0.0)(query(expr, t1))
    qos_vals = [rows[t]["qos"] for t in sorted(rows) if t >= t0 and "qos" in rows[t]]
    events = [json.loads(l) for l in open(os.path.join(run_dir, "events.jsonl")) if l.strip()]
    moves = [e for e in events if e["kind"] == "migration_done"]
    summary = {
        "run_id": run, "start_utc": start, "end_utc": end,
        "qos_mean": round(sum(qos_vals) / len(qos_vals), 3) if qos_vals else None,
        "qos_min": round(min(qos_vals), 3) if qos_vals else None,
        "qos_below_0_8_s": STEP * sum(1 for v in qos_vals if v < 0.8),
        "e2e_p95_s": round(one(f"histogram_quantile(0.95, sum by (le) (increase(onco_e2e_duration_seconds_bucket[{window}])))"), 2),
        "e2e_p95_urgent_s": round(one(f'histogram_quantile(0.95, sum by (le) (increase(onco_e2e_duration_seconds_bucket{{urgent="true"}}[{window}])))'), 2),
        "studies": {e: round(one(f'sum(increase(onco_studies_total{{event="{e}"}}[{window}]))'))
                    for e in ("arrived", "completed", "lost")},
        "cache": {r: round(one(f'sum(increase(onco_cache_total{{result="{r}"}}[{window}]))'))
                  for r in ("hit", "miss", "new")},
        "state_mib": {op: round(one(f'sum(increase(onco_state_bytes_total{{op="{op}"}}[{window}]))') / 2**20, 2)
                      for op in ("save", "restore")},
        "state_seconds": {op: round(one(f'sum(increase(onco_state_seconds_total{{op="{op}"}}[{window}]))'), 2)
                          for op in ("save", "restore")},
        "migrations": [{"t": e["t"], "component": e.get("component"), "origin": e["origin"],
                        "target": e["target"], "ready_s": e.get("ready_s")} for e in moves],
    }
    json.dump(summary, open(os.path.join(run_dir, "onco-summary.json"), "w"), indent=1)
    print(json.dumps({k: v for k, v in summary.items() if k != "migrations"}))
    print(f"migrations: {len(moves)}")


if __name__ == "__main__":
    main()
