"""Summary of the runs of a scenario: one row per run, and the arms compared seed by seed.

  python3 -m macon report scenarios/<x>.yaml [--prometheus URL]

Per run (window: load start .. end of the run, from manifest.json; read-only
Prometheus queries every 5 s):
  qos_mean, qos_min        application QoS (app_qos; averaged over the apps)
  t_qos_ge_0_9, t_qos_ge_0_5, t_qos_lt_0_8   seconds at each level
  p95_max_s                worst end-to-end p95 (ubench, or the contract's app_e2e_duration_seconds)
  migrations, pause_s      moves done by the agents and the seconds they took
  cores_s_<tier>           core-seconds the app's pods used on each tier (edge/fog/cloud)
  cost_units               sum of core-seconds x tier price (edge 1, fog 2, cloud 4)
  stall_s                  seconds the testbed was stalled (host sleep or freeze; macon/health.py)

A run with a stall is not valid: its seed is dropped from every arm (medians and
comparisons stay paired) and listed in summary.md; --keep-stalled keeps it.

Comparison: for every pair of arms, the seeds both have; median of each arm, the
median difference and the exact Wilcoxon signed-rank test (scripts/compare-runs.py).
Writes results/<scenario>-report/runs.csv, runs.json and summary.md.
"""
import argparse
import csv
import glob
import itertools
import json
import os
import statistics
import sys
import urllib.parse
import urllib.request

from macon import health
from macon import scenario as scenario_mod
from macon.runner import results_dir

STEP = 5
PRICE = {"edge": 1.0, "fog": 2.0, "cloud": 4.0}
METRICS = ("qos_mean", "t_qos_ge_0_9", "t_qos_ge_0_5", "t_qos_lt_0_8", "qos_min", "p95_max_s",
           "migrations", "pause_s", "cost_units")
HIGHER_IS_BETTER = {"qos_mean", "t_qos_ge_0_9", "t_qos_ge_0_5", "qos_min"}


def wilcoxon_exact(diffs):
    """Exact signed-rank test (same as scripts/compare-runs.py, which needs matplotlib).
    Returns W+, one-sided p (b < a), two-sided p."""
    d = [x for x in diffs if x != 0]
    n = len(d)
    if n == 0:
        return 0.0, 1.0, 1.0
    order = sorted(range(n), key=lambda i: abs(d[i]))
    ranks = [0.0] * n
    i = 0
    while i < n:                                  # average ranks for ties in |d|
        j = i
        while j + 1 < n and abs(d[order[j + 1]]) == abs(d[order[i]]):
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    w_plus = sum(r for r, x in zip(ranks, d) if x > 0)
    dist = [sum(r for r, s in zip(ranks, signs) if s) for signs in itertools.product((0, 1), repeat=n)]
    total = len(dist)
    p_less = sum(1 for w in dist if w <= w_plus) / total
    mean = sum(ranks) / 2
    p_two = min(1.0, sum(1 for w in dist if abs(w - mean) >= abs(w_plus - mean)) / total)
    return w_plus, p_less, p_two


def prom(url, expr, at):
    u = f"{url}/api/v1/query?" + urllib.parse.urlencode({"query": expr, "time": at})
    body = json.load(urllib.request.urlopen(u, timeout=60))
    if body.get("status") != "success":
        raise RuntimeError(f"{expr}: {body}")
    return body["data"]["result"]


def scalar(url, expr, at, default=None):
    r = prom(url, expr, at)
    return float(r[0]["value"][1]) if r else default


def run_row(run_dir, sc, url):
    m = json.load(open(os.path.join(run_dir, "manifest.json")))
    t = m.get("times", {})
    if m.get("status") != "ok" or "load_start" not in t or "end" not in t:
        return None
    s, e = int(t["load_start"]["epoch"]), int(t["end"]["epoch"])
    rng = f"{e - s}s"
    apps = "|".join(a["name"] for a in sc["apps"])
    namespaces = "|".join(a["namespace"] for a in sc["apps"])
    qos = f'avg(app_qos{{app=~"{apps}"}})'
    row = {"run": m["run_id"], "arm": m["arm"], "seed": m["seed"], "policy": m.get("policy"),
           "window_s": e - s,
           "qos_mean": scalar(url, f"avg_over_time(({qos})[{rng}:{STEP}s])", e),
           "qos_min": scalar(url, f"min_over_time(({qos})[{rng}:{STEP}s])", e),
           "p95_max_s": scalar(url, f'max_over_time((histogram_quantile(0.95, sum by (le) (rate('
                                    f'{{__name__=~"ubench_e2e_duration_seconds_bucket|app_e2e_duration_seconds_bucket",app=~"{apps}"}}[30s]))))[{rng}:{STEP}s])', e)}
    for key, cond in (("t_qos_ge_0_9", ">= bool 0.9"), ("t_qos_ge_0_5", ">= bool 0.5"), ("t_qos_lt_0_8", "< bool 0.8")):
        row[key] = scalar(url, f"sum_over_time((({qos}) {cond})[{rng}:{STEP}s]) * {STEP}", e, 0.0)
    cost = 0.0
    for r in prom(url, f'sum by (continuum_tier) (sum_over_time((sum by (continuum_tier) (k8s_pod_cpu_utilization_ratio'
                       f'{{k8s_namespace_name=~"{namespaces}"}}))[{rng}:{STEP}s])) * {STEP}', e):
        tier = r["metric"].get("continuum_tier", "?")
        v = float(r["value"][1])
        row[f"cores_s_{tier}"] = round(v, 1)
        cost += PRICE.get(tier, 1.0) * v
    row["cost_units"] = round(cost, 1)
    moves = pause = 0
    for path in glob.glob(os.path.join(run_dir, "agent-*", "events.jsonl")):
        for line in open(path):
            if '"migration_done"' in line:
                ev = json.loads(line)
                if ev.get("kind") == "migration_done":
                    moves += 1
                    pause += float(ev.get("seconds") or 0.0)
    row["migrations"], row["pause_s"] = moves, round(pause, 1)
    h = health.check(url, s, e)
    row["stall_s"], row["valid"] = h["stall_s"], h["ok"]
    return row


def compare(rows, arms):
    wilcoxon = wilcoxon_exact
    by = {(r["arm"], r["seed"]): r for r in rows}
    out = []
    for a, b in itertools.combinations(arms, 2):
        seeds = sorted(s for (arm, s) in by if arm == a and (b, s) in by)
        if not seeds:
            continue
        for key in METRICS:
            va = [by[(a, s)][key] for s in seeds]
            vb = [by[(b, s)][key] for s in seeds]
            if any(v is None for v in va + vb):
                continue
            diffs = [y - x for x, y in zip(va, vb)]
            w, p_less, p_two = wilcoxon(diffs)
            out.append({"a": a, "b": b, "metric": key, "n": len(seeds),
                        "median_a": statistics.median(va), "median_b": statistics.median(vb),
                        "median_diff_b_minus_a": statistics.median(diffs),
                        "b_better_in": sum(1 for d in diffs if (d > 0) == (key in HIGHER_IS_BETTER) and d != 0),
                        "p_two_sided": round(p_two, 4)})
    return out


def fmt(v):
    if v is None:
        return "-"
    return f"{v:.3f}" if isinstance(v, float) and abs(v) < 10 else (f"{v:.0f}" if isinstance(v, float) else str(v))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="macon report", description=__doc__.split("\n")[0])
    ap.add_argument("scenario")
    ap.add_argument("--prometheus", default=os.environ.get("PROMETHEUS_URL", "http://localhost:9090"))
    ap.add_argument("--keep-stalled", action="store_true", help="keep runs during which the testbed stalled")
    a = ap.parse_args(argv)
    sc = scenario_mod.load(a.scenario)
    rows = []
    for arm in sc["arms"]:
        for seed in sc["seeds"]:
            d = os.path.join(results_dir(), f"{sc['name']}-{arm}-s{seed}")
            if os.path.exists(os.path.join(d, "manifest.json")):
                r = run_row(d, sc, a.prometheus)
                if r:
                    rows.append(r)
    if not rows:
        sys.exit(f"no finished run of {sc['name']} in {results_dir()}")
    out = os.path.join(results_dir(), f"{sc['name']}-report")
    os.makedirs(out, exist_ok=True)
    keys = sorted({k for r in rows for k in r}, key=lambda k: (k not in ("run", "arm", "seed", "policy"), k))
    with open(os.path.join(out, "runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    stalled = [r for r in rows if not r.get("valid", True)]
    dropped = sorted({r["seed"] for r in stalled}) if not a.keep_stalled else []
    all_rows, rows = rows, [r for r in rows if r["seed"] not in dropped]
    cmp = compare(rows, sc["arms"])
    with open(os.path.join(out, "runs.json"), "w") as f:
        json.dump({"scenario": sc["name"], "runs": all_rows, "dropped_seeds": dropped, "comparison": cmp}, f, indent=1)

    lines = [f"# {sc['name']}: {len(rows)} runs", ""]
    for r in stalled:
        lines.append(f"Testbed stalled {r['stall_s']} s during {r['run']} (host sleep or freeze): "
                     + (f"seed {r['seed']} dropped from every arm." if dropped else "kept (--keep-stalled)."))
    if stalled:
        lines.append("")
    lines += [
             "Median per arm (range over seeds). QoS time columns in seconds.", "",
             "| Arm | n | " + " | ".join(METRICS) + " |", "|---|---|" + "---|" * len(METRICS)]
    for arm in sc["arms"]:
        rs = [r for r in rows if r["arm"] == arm]
        if not rs:
            continue
        cells = []
        for k in METRICS:
            vals = [r[k] for r in rs if r.get(k) is not None]
            cells.append(f"{fmt(statistics.median(vals))} [{fmt(min(vals))}, {fmt(max(vals))}]" if vals else "-")
        lines.append(f"| {arm} | {len(rs)} | " + " | ".join(cells) + " |")
    lines += ["", "Paired by seed (b - a; exact Wilcoxon, two-sided).", "",
              "| a | b | metric | n | median a | median b | median b - a | b better in | p |", "|---|---|---|---|---|---|---|---|---|"]
    for c in cmp:
        if c["metric"] in ("qos_mean", "t_qos_lt_0_8", "t_qos_ge_0_9", "migrations", "cost_units"):
            lines.append(f"| {c['a']} | {c['b']} | {c['metric']} | {c['n']} | {fmt(c['median_a'])} | "
                         f"{fmt(c['median_b'])} | {fmt(c['median_diff_b_minus_a'])} | {c['b_better_in']}/{c['n']} | "
                         f"{c['p_two_sided']} |")
    with open(os.path.join(out, "summary.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\n--- {out}/summary.md, runs.csv, runs.json")


if __name__ == "__main__":
    main()
