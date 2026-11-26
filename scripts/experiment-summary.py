#!/usr/bin/env python3
"""Stage 4 of an experiment: derived metrics and cost J -> results/<RUN>/summary.json.

Inputs (all in results/<RUN>/): manifest.json, load.json, series.csv,
events.jsonl, k6-summary.json; weights and SLO from experiments/cost.json.

Per migration (times measured by the agent, except detection and recovery):
  detection_s  first sample with p95 > SLO -> decision (migration_planned)
  ready_s      decision -> new pod Ready on the target (the app serves again)
  old_gone_s   decision -> old pod deleted (it drains its queue first)
  recovery_s   decision -> first sample with p95 <= SLO again (includes ready_s)
Server-side p95 comes from a rate window (manifest rate_window, 15 s), so it
lags reality by up to one window; detection and recovery include that lag
(same for every policy).

Usage: make experiment-summary RUN=exp001
"""
import csv
import datetime as dt
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def fail(msg):
    sys.exit(f"ABORTED: {msg}")


def ts(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def load_json(path):
    if not os.path.exists(path):
        fail(f"{os.path.relpath(path, ROOT)} missing")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_series(path):
    """{metric: {node: [(unix, value or None), ...]}} sorted by time."""
    out = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            v = float(r["value"]) if r["value"] != "" else None
            out.setdefault(r["metric"], {}).setdefault(r["continuum_node"], []).append((float(r["unix"]), v))
    for nodes in out.values():
        for samples in nodes.values():
            samples.sort()
    return out


def read_events(path):
    events = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    e = json.loads(line)
                    e["unix"] = ts(e["t"])
                    events.append(e)
    return events


def r(x, nd=1):
    return None if x is None else round(x, nd)


def main():
    run_id = os.environ.get("RUN", "")
    run_dir = os.path.join(ROOT, "results", run_id)
    if not run_id or not os.path.isdir(run_dir):
        fail(f"results/{run_id} not found")
    manifest = load_json(os.path.join(run_dir, "manifest.json"))
    if "window" not in manifest:
        fail(f"run 'make experiment-collect RUN={run_id}' first")
    cost = load_json(os.path.join(ROOT, "experiments", "cost.json"))
    series = read_series(os.path.join(run_dir, "series.csv"))
    events = read_events(os.path.join(run_dir, "events.jsonl"))
    k6 = load_json(os.path.join(run_dir, "k6-summary.json"))["metrics"]

    slo = float(cost["slo_p95_ms"])
    step = manifest["window"]["step_s"]
    p95 = series.get("app_p95_ms_all", {}).get("", [])
    if not p95:
        fail("series.csv has no app_p95_ms_all: re-run experiment-collect with the current script")

    # --- server side ---------------------------------------------------------
    values = [v for _, v in p95 if v is not None]
    violation_s = step * sum(1 for _, v in p95 if v is not None and v > slo)
    server = {
        "p95_ms_max": r(max(values) if values else None),
        "p95_ms_mean": r(sum(values) / len(values) if values else None),
        "slo_violation_s": violation_s,
    }

    def first_after(t0, pred):
        for t, v in p95:
            if t >= t0 and pred(v):
                return t
        return None

    def crossing_before(t_decision):
        """Start of the violation episode that the decision reacted to."""
        start = None
        for t, v in p95:
            if t > t_decision:
                break
            above = v is not None and v > slo
            if above and start is None:
                start = t
            elif not above:
                start = None
        return start

    # --- migrations ----------------------------------------------------------
    migrations, planned = [], None
    for e in events:
        if e["kind"] == "migration_planned":
            planned = e
        elif e["kind"] in ("migration_done", "migration_failed"):
            ok = e["kind"] == "migration_done"
            back_home = e.get("target") == manifest.get("app", {}).get("start_node")
            m = {"kind": "return" if back_home else "leave",
                 "origin": e.get("origin"), "target": e.get("target"), "ok": ok,
                 "decided_utc": planned["t"] if planned else None,
                 "reason": planned.get("reason") if planned else None,
                 "ready_s": e.get("ready_s"), "old_gone_s": e.get("seconds")}
            if planned and not back_home:   # a return is not triggered by the SLO
                crossed = crossing_before(planned["unix"])
                m["detection_s"] = r(planned["unix"] - crossed) if crossed else None
            if ok and planned and not back_home:
                back = first_after(planned["unix"], lambda v: v is None or v <= slo)
                m["recovery_s"] = r(back - planned["unix"]) if back else None
            migrations.append(m)
            planned = None

    # --- resource use: tier cost of the node hosting the app, over time ------
    # From the load start to the end of the window (same span in every run). The
    # agent starts just before the load, so its first export may be missing:
    # gaps take the last known node, starting with the run's start node.
    tiers = {name: n["tier"] for name, n in manifest.get("nodes", {}).items()}
    where = {t: node for node, samples in series.get("app_placement", {}).items()
             for t, v in samples if v == 1}
    load_start = ts(manifest["load"]["started_utc"])
    current = manifest.get("app", {}).get("start_node")
    resource, node_seconds = 0.0, {}
    for t, _ in p95:
        if t < load_start:
            continue
        current = where.get(t, current)
        node_seconds[current] = node_seconds.get(current, 0) + step
        resource += step * cost["tier_cost_per_s"].get(tiers.get(current), 0.0)

    # --- client side (k6) ------------------------------------------------------
    val = lambda name, key: k6.get(name, {}).get("values", {}).get(key)
    failed = int(val("http_req_failed", "passes") or 0)
    dropped = int(val("dropped_iterations", "count") or 0)
    d = "http_req_duration"
    client = {
        "requests": int(val("iterations", "count") or 0),
        "failed": failed, "dropped": dropped,
        "p50_ms": r(val(d, "med")), "p95_ms": r(val(d, "p(95)")),
        "p99_ms": r(val(d, "p(99)")), "max_ms": r(val(d, "max")),
    }

    # --- cost J ----------------------------------------------------------------
    w = cost["weights"]
    terms = {"slo_violation_s": violation_s, "lost_requests": failed + dropped,
             "migrations": len(migrations), "resource": r(resource)}
    weighted = {k: (None if terms[k] is None else round(w[k] * terms[k], 2)) for k in terms}
    j = round(sum(v for v in weighted.values() if v is not None), 2)

    load = manifest.get("load", {})
    summary = {
        "run_id": run_id,
        "policy": manifest.get("policy"),
        "load": {"profile": load.get("profile"), "seed": load.get("seed")},
        "git_sha": manifest.get("git", {}).get("sha"),
        "git_dirty": manifest.get("git", {}).get("dirty"),
        "slo_p95_ms": slo,
        "rate_window": manifest.get("rate_window", "30s"),
        "server": server,
        "client": client,
        "migrations": migrations,
        "app_node_seconds": node_seconds,
        "cost": {"terms": terms, "weights": w, "weighted": weighted, "J": j,
                 "tier_cost_per_s": cost["tier_cost_per_s"]},
    }
    with open(os.path.join(run_dir, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1)

    pol = summary["policy"] or {}
    print(f"--- {run_id}: policy={pol.get('name')} load={load.get('profile')}/seed {load.get('seed')}")
    print(f"server: p95 max={server['p95_ms_max']} ms, SLO {slo:.0f} ms violated {violation_s} s")
    print(f"client: {client['requests']} requests, failed={failed} dropped={dropped}, "
          f"p95={client['p95_ms']} ms p99={client['p99_ms']} ms")
    for m in migrations:
        print(f"{m['kind']} {m['origin']} -> {m['target']} ok={m['ok']}: detection={m.get('detection_s')} s "
              f"ready={m['ready_s']} s old pod gone={m['old_gone_s']} s recovery={m.get('recovery_s')} s")
    print(f"app on: {node_seconds}")
    print(f"J = {j}  ({', '.join(f'{k}={v}' for k, v in weighted.items())})")


if __name__ == "__main__":
    main()
