#!/usr/bin/env python3
"""Collect every results/*/summary.json into results/summary.csv (one row per run)
and print mean +- sd per (policy, params, profile) group.

Usage: make experiments-table
"""
import csv
import datetime as dt
import glob
import json
import os
import statistics

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
COLUMNS = ["run_id", "policy", "params", "profile", "seed", "rate_window", "git_sha", "git_dirty",
           "J", "slo_violation_s", "lost_requests", "failed", "dropped", "migrations", "resource",
           "client_p95_ms", "client_p99_ms", "server_p95_max_ms",
           "detection_s", "ready_s", "recovery_s", "load_start_local", "load_end_local"]
GROUP_STATS = ["J", "slo_violation_s", "lost_requests", "migrations", "client_p95_ms", "recovery_s"]


def row(s):
    terms = s["cost"]["terms"]
    first = s["migrations"][0] if s["migrations"] else {}
    pol = s.get("policy") or {}
    return {
        "run_id": s["run_id"], "policy": pol.get("name"),
        "params": json.dumps(pol.get("params", {}), sort_keys=True),
        "profile": s["load"]["profile"], "seed": s["load"]["seed"],
        "rate_window": s.get("rate_window", "30s"),
        "git_sha": (s.get("git_sha") or "")[:7], "git_dirty": s.get("git_dirty"),
        "J": s["cost"]["J"], "slo_violation_s": terms["slo_violation_s"],
        "lost_requests": terms["lost_requests"], "failed": s["client"]["failed"],
        "dropped": s["client"]["dropped"], "migrations": terms["migrations"],
        "resource": terms["resource"], "client_p95_ms": s["client"]["p95_ms"],
        "client_p99_ms": s["client"]["p99_ms"], "server_p95_max_ms": s["server"]["p95_ms_max"],
        "detection_s": first.get("detection_s"), "ready_s": first.get("ready_s"),
        "recovery_s": first.get("recovery_s"),
    }


def fmt(values):
    values = [v for v in values if isinstance(v, (int, float))]
    if not values:
        return "-"
    m = statistics.mean(values)
    sd = statistics.stdev(values) if len(values) > 1 else 0.0
    return f"{m:.1f}±{sd:.1f}"


def local_time(text):
    if not text:
        return ""
    t = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return t.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def main():
    rows = []
    for path in sorted(glob.glob(os.path.join(ROOT, "results", "*", "summary.json"))):
        with open(path) as f:
            r = row(json.load(f))
        manifest_path = os.path.join(os.path.dirname(path), "manifest.json")
        load = json.load(open(manifest_path)).get("load", {}) if os.path.exists(manifest_path) else {}
        r["load_start_local"] = local_time(load.get("started_utc"))
        r["load_end_local"] = local_time(load.get("finished_utc"))
        rows.append(r)
    if not rows:
        print("no results/*/summary.json yet")
        return
    out = os.path.join(ROOT, "results", "summary.csv")
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    print(f"--- results/summary.csv: {len(rows)} runs")

    tz = dt.datetime.now().astimezone().strftime("%Z, UTC%z")
    print(f"--- runs (load start/end in local time: {tz})")
    for r in sorted(rows, key=lambda r: r["load_start_local"]):
        print(f"  {r['run_id']:<24} seed {r['seed']!s:<3} {r['load_start_local']} -> {r['load_end_local'][11:]}"
              f"  migrations={r['migrations']} J={r['J']}")
    print()
    groups = {}
    for r in rows:
        # Never average runs measured differently (rate window).
        groups.setdefault((r["policy"], r["params"], r["profile"], r["rate_window"]), []).append(r)
    header = ["policy", "profile", "window", "n"] + GROUP_STATS
    print("  ".join(f"{h:>15}" for h in header))
    for (policy, params, profile, window), rs in sorted(groups.items()):
        cells = [policy, profile, window, str(len(rs))] + [fmt(r[k] for r in rs) for k in GROUP_STATS]
        print("  ".join(f"{c:>15}" for c in cells))
        if params != "{}":
            print(f"{'':>15}  params {params}")


if __name__ == "__main__":
    main()
