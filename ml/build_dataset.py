#!/usr/bin/env python3
"""Build the breach-prediction dataset from saved runs (stdlib only).

For every run, the metrics the agent would have seen are replayed every 5 s
(the same PromQL as the agent's metrics conf, evaluated with query_range over the
run window; read-only Prometheus queries) into agent/predict_features.History,
and agent/predict_features.compute() gives the features: the very code the
proactive policies run online.

One row per 5 s per run:
  run, policy, seed, t_s (since load start), node (of the component), qos_ok
  (QoS >= qos_min now), below_n (consecutive samples below qos_min, the reactive
  rule), onset (1 = first sample of a breach), healthy_before_s (time since the
  last sample below qos_min, or since load start), the features, and the label
  y = 1 if QoS < qos_min at any sample in (t, t + horizon].

Runs with an agent (reactive): a migration changes the future, so a row is
dropped when a migration was planned in (t, t + horizon] before any breach in
that interval (the label would describe the agent's action, not the load).
Passive runs are used as they are.

The replayed inputs of each run are cached in <out-dir>/inputs/<run>.json.gz,
so the dataset can be rebuilt without Prometheus (--offline).

Runs: directories with an onco-summary.json (v0.5 onco runs) or a manifest.json
with "times" (runs of `macon run`: window load_start..end, arm as policy, agent
events in <run>/agent-*/events.jsonl).

Usage (from the repo root):
  python3 ml/build_dataset.py --results results --runs '<run glob>' \\
      --metrics <agent metrics conf> --component <migrable component> --name <dataset> [--horizon 30]
"""
import argparse
import csv
import datetime as dt
import glob
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "agent"))
import predict_features as pf  # noqa: E402

STEP = 5
NEEDED = ("app_qos", "stage_s", "node_cpu_cores", "arrivals_per_min", "offered_now_cores")
CAPACITY = {"rpi": 1.0, "gateway": 2.0, "vm": 4.0}       # = qos_threshold DEFAULTS
NODE_CPU = {"query": "k8s_node_cpu_utilization_ratio", "type": "per_node", "node_label": "continuum_node"}


def policy_metrics(policy, app_conf):
    """The metrics a policy asks for (get_required_metrics), with the placeholders the
    agent fills ({app} {namespace} {component} {cpu_s}) taken from the run's app conf,
    plus the agent's own node CPU. Loaded without the agent (no spade needed)."""
    import importlib.util
    import types
    if "cnp" not in sys.modules:                            # policy_lib imports cnp (spade)
        sys.modules["cnp"] = types.SimpleNamespace(REMOTE="@cnp", score=lambda *a, **k: 0.0,
                                                   backoff_s=lambda *a, **k: 0.0)

    class Policy:
        params = {}

        def __init__(self, agent):
            self.agent = agent

        def param(self, name, default=None):
            return self.params.get(name, getattr(self, "DEFAULTS", {}).get(name, default))
    path = os.path.join(HERE, "..", "agent", "policies", f"{policy}.py")
    spec = importlib.util.spec_from_file_location(f"dataset_policy_{policy}", path)
    mod = importlib.util.module_from_spec(spec)
    mod.Policy = Policy
    spec.loader.exec_module(mod)
    wanted = mod.CustomPolicy(None).get_required_metrics()
    comps = app_conf["components"]
    moving = sorted((c for c, s in comps.items() if s.get("migrable")),
                    key=lambda c: comps[c].get("priority", 1_000_000))
    comp = moving[0]
    fill = {"{app}": app_conf.get("name", ""), "{namespace}": app_conf.get("namespace", ""),
            "{component}": comp, "{cpu_s}": str(comps[comp].get("cpu_s", 0))}
    out = {"node_cpu_cores": NODE_CPU}
    for name, m in wanted.items():
        cfg = {"query": m, "type": "scalar"} if isinstance(m, str) else dict(m)
        for k, v in fill.items():
            cfg["query"] = cfg["query"].replace(k, v)
        out[name] = cfg
    return out, comp


def home_node(run_dir, component):
    """Initial node of `component` in a macon run (from its scenario and app plug-in)."""
    path = os.path.join(run_dir, "scenario.json")
    if not os.path.exists(path):
        return None
    sys.path.insert(0, os.path.join(HERE, ".."))
    import importlib
    scenario = json.load(open(path))
    for app in scenario.get("apps", []):
        mod = importlib.import_module("macon.apps." + app["type"].replace("-", "_"))
        if hasattr(mod, "placement"):
            node = mod.placement(app, scenario).get(component)
            if node:
                return node
    return None


def ts(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def prom(url, path, **params):
    u = f"{url}/api/v1/{path}?" + urllib.parse.urlencode(params)
    body = json.load(urllib.request.urlopen(u, timeout=60))
    if body.get("status") != "success":
        sys.exit(f"ABORTED: {params}: {body}")
    return body["data"]["result"]


def is_run(run_dir):
    if os.path.exists(os.path.join(run_dir, "onco-summary.json")):
        return True
    path = os.path.join(run_dir, "manifest.json")
    return os.path.exists(path) and "times" in json.load(open(path))


def run_info(run_dir):
    """policy, seed, start, end, migration plans of a saved run (onco or macon run)."""
    name = os.path.basename(run_dir.rstrip("/"))
    manifest = {}
    if os.path.exists(os.path.join(run_dir, "manifest.json")):
        manifest = json.load(open(os.path.join(run_dir, "manifest.json")))
    if os.path.exists(os.path.join(run_dir, "onco-summary.json")):
        summary = json.load(open(os.path.join(run_dir, "onco-summary.json")))
        start_utc, end_utc = summary["start_utc"], summary["end_utc"]
    else:                                                  # macon run
        times = manifest["times"]
        start_utc, end_utc = times["load_start"]["utc"], times["end"]["utc"]
    m = re.search(r"-(passive|[a-z_]+)-s(\d+)$", name)
    policy = manifest.get("policy") or manifest.get("arm") or (m.group(1) if m else "unknown")
    seed = manifest.get("seed") or (int(m.group(2)) if m else None)
    plans = []
    for events in [os.path.join(run_dir, "events.jsonl")] + glob.glob(os.path.join(run_dir, "agent-*", "events.jsonl")):
        if os.path.exists(events):
            for line in open(events):
                if line.strip():
                    e = json.loads(line)
                    if e.get("kind") == "migration_planned":
                        plans.append(ts(e["t"]))
    return {"run": name, "policy": policy, "seed": seed, "profile": manifest.get("profile"),
            "start": ts(start_utc), "end": ts(end_utc),
            "start_utc": start_utc, "end_utc": end_utc, "plans": sorted(plans), "dir": run_dir}


def replay(info, metrics, component, url):
    """{t: knowledge}, {t: node}, {node: profile} for the run window."""
    t0, t1 = info["start"], info["end"]
    knowledge = {}
    for name in NEEDED:
        cfg = metrics[name]
        labels = cfg.get("node_label", "continuum_node")
        labels = [labels] if isinstance(labels, str) else labels
        for r in prom(url, "query_range", query=cfg["query"], start=t0, end=t1, step=STEP):
            for t, v in r["values"]:
                k = knowledge.setdefault(str(float(t)), {})
                value = pf.clean(v)
                if cfg.get("type", "scalar") == "per_node":
                    if all(r["metric"].get(l) for l in labels):
                        k.setdefault(name, {})["->".join(r["metric"][l] for l in labels)] = value
                elif name not in k:          # the agent takes the first result
                    k[name] = value
    placement = {}
    q = (f'max by (continuum_node) (macon_app_placement{{component="{component}", '
         f'run_id="{info["run"]}"}}) == 1')
    for r in prom(url, "query_range", query=q, start=t0, end=t1, step=STEP):
        for t, _ in r["values"]:
            placement[str(float(t))] = r["metric"]["continuum_node"]
    profiles = {}
    for r in prom(url, "query", query="k8s_node_cpu_utilization_ratio", time=t0 + 60):
        node, profile = r["metric"].get("continuum_node"), r["metric"].get("continuum_profile")
        if node and profile:
            profiles[node] = profile
    return knowledge, placement, profiles


def build_rows(info, cache, component, horizon, qos_min):
    knowledge = {float(t): k for t, k in cache["knowledge"].items()}
    placement = {float(t): n for t, n in cache["placement"].items()}
    profiles = cache["profiles"]
    t0, t1 = info["start"], info["end"]
    grid = [t for t in sorted(knowledge) if t0 <= t <= t1]
    if not grid:
        return [], {}
    qos = {t: pf.clean(knowledge[t].get("app_qos")) for t in grid}
    home = next((placement[t] for t in grid if t in placement), None) or info.get("home")
    history = pf.History()
    node, rows, dropped = home, [], {"no_features": 0, "horizon": 0, "migration": 0}
    last_bad = None                       # time of the last sample below qos_min before t
    for i, t in enumerate(grid):
        if i and qos[grid[i - 1]] is not None and qos[grid[i - 1]] < qos_min:
            last_bad = grid[i - 1]
        node = placement.get(t, node)
        cap = CAPACITY.get(profiles.get(node), 1.0)
        history.add(t, pf.sample_from_knowledge(knowledge[t], component, node, cap))
        feats = pf.compute(history)
        if feats is None:
            dropped["no_features"] += 1
            continue
        future = [s for s in grid[i + 1:] if s <= t + horizon]
        if t + horizon > t1 or sum(qos[s] is not None for s in future) < 0.8 * horizon / STEP:
            dropped["horizon"] += 1
            continue
        breach = [s for s in future if qos[s] is not None and qos[s] < qos_min]
        first = breach[0] if breach else None
        moved = [m for m in info["plans"] if t < m <= t + horizon]
        if moved and (first is None or moved[0] < first):
            dropped["migration"] += 1
            continue
        prev = qos.get(grid[i - 1]) if i else None
        onset = int(qos[t] < qos_min and prev is not None and prev >= qos_min)
        rows.append({"run": info["run"], "policy": info["policy"], "seed": info["seed"],
                     "t_s": round(t - t0, 1), "node": node, "qos_ok": int(qos[t] >= qos_min),
                     "below_n": pf.below_cycles(history, qos_min), "onset": onset,
                     "healthy_before_s": round(t - (t0 if last_bad is None else last_bad), 1),
                     **{k: round(v, 6) for k, v in feats.items()},
                     "y": int(first is not None),
                     "breach_in_s": "" if first is None else round(first - t, 1)})
    return rows, dropped


def git_sha():
    try:
        return subprocess.run(["git", "-C", HERE, "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--results", default="results", help="results directory with the saved runs")
    ap.add_argument("--runs", nargs="+", required=True, help="run dir globs inside --results")
    ap.add_argument("--metrics", help="the agent's metrics conf for this app "
                    "(needs the entries of predict_features: app_qos, arrivals_per_min, ...)")
    ap.add_argument("--policy", help="instead of --metrics: take the metrics from this policy's "
                    "get_required_metrics(), filled from each run's apps/<app>/app.conf (macon runs)")
    ap.add_argument("--app", help="with --policy: the app (default: the first one of the run)")
    ap.add_argument("--component", help="migrable component whose node is followed "
                    "(default with --policy: the one the agent would move)")
    ap.add_argument("--horizon", type=float, default=60.0, help="label horizon H (s)")
    ap.add_argument("--qos-min", type=float, default=0.8)
    ap.add_argument("--out-dir", default=None, help="default: <results>/ml")
    ap.add_argument("--name", required=True, help="dataset name: <out-dir>/<name>.csv and .json")
    ap.add_argument("--prometheus", default=os.environ.get("PROMETHEUS_URL", "http://localhost:9090"))
    ap.add_argument("--offline", action="store_true", help="use only the cached inputs")
    ap.add_argument("--refresh", action="store_true", help="query Prometheus even if cached")
    a = ap.parse_args()

    out_dir = a.out_dir or os.path.join(a.results, "ml")
    name = a.name
    dirs = sorted({d for g in a.runs for d in glob.glob(os.path.join(a.results, g)) if is_run(d)})
    if not dirs:
        sys.exit(f"ABORTED: no run (onco-summary.json or macon manifest.json) matches {a.runs} in {a.results}")
    if a.policy:
        apps_dir = os.path.join(dirs[0], "apps")
        app = a.app or sorted(os.listdir(apps_dir))[0]
        conf_path = os.path.join(apps_dir, app, "app.conf")
        metrics, comp = policy_metrics(a.policy, json.load(open(conf_path)))
        a.component = a.component or comp
        a.metrics = os.path.join(out_dir, f"{name}-metrics.json")
        os.makedirs(out_dir, exist_ok=True)
        with open(a.metrics, "w") as f:
            json.dump(metrics, f, indent=1)
        print(f"metrics from policy {a.policy} ({conf_path}), component {a.component} -> {a.metrics}")
    elif not (a.metrics and a.component):
        sys.exit("ABORTED: give --metrics and --component, or --policy")
    metrics = json.load(open(a.metrics))
    missing = [n for n in NEEDED if n not in metrics]
    if missing:
        sys.exit(f"ABORTED: {a.metrics} lacks {missing}")
    os.makedirs(os.path.join(out_dir, "inputs"), exist_ok=True)

    all_rows, sources = [], []
    for d in dirs:
        info = run_info(d)
        info["home"] = home_node(d, a.component)
        path = os.path.join(out_dir, "inputs", f"{info['run']}.json.gz")
        if os.path.exists(path) and not a.refresh:
            cache = json.load(gzip.open(path, "rt"))
        elif a.offline:
            sys.exit(f"ABORTED: --offline and no cache {path}")
        else:
            k, p, prof = replay(info, metrics, a.component, a.prometheus)
            if not k:
                sys.exit(f"ABORTED: no data for {info['run']} in Prometheus")
            cache = {"run": info["run"], "start_utc": info["start_utc"], "end_utc": info["end_utc"],
                     "step_s": STEP, "queries": {n: metrics[n]["query"] for n in NEEDED},
                     "knowledge": k, "placement": p, "profiles": prof}
            with gzip.open(path, "wt") as f:
                json.dump(cache, f)
        rows, dropped = build_rows(info, cache, a.component, a.horizon, a.qos_min)
        all_rows += rows
        ok = [r for r in rows if r["qos_ok"]]
        sources.append({"run": info["run"], "policy": info["policy"], "seed": info["seed"],
                        "profile": info["profile"], "start_utc": info["start_utc"],
                        "end_utc": info["end_utc"], "rows": len(rows),
                        "rows_qos_ok": len(ok), "positives_qos_ok": sum(r["y"] for r in ok),
                        "onsets": sum(r["onset"] for r in rows), "migrations_planned": len(info["plans"]),
                        "dropped": dropped})
        print(f"{info['run']}: {len(rows)} rows ({len(ok)} with QoS ok, "
              f"{sum(r['y'] for r in ok)} positive), {sources[-1]['onsets']} onsets, dropped {dropped}")
    if not all_rows:
        sys.exit("ABORTED: no rows")

    csv_path = os.path.join(out_dir, f"{name}.csv")
    with open(csv_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(all_rows[0]))
        w.writeheader()
        w.writerows(all_rows)
    ok = [r for r in all_rows if r["qos_ok"]]
    meta = {"dataset": name, "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "git_sha": git_sha(), "horizon_s": a.horizon, "qos_min": a.qos_min, "step_s": STEP,
            "component": a.component,
            "metrics_conf": os.path.relpath(os.path.abspath(a.metrics), os.path.join(HERE, "..")),
            "metrics_conf_sha256": hashlib.sha256(open(a.metrics, "rb").read()).hexdigest(),
            "features": pf.FEATURES, "label": f"y = 1 if QoS < {a.qos_min} at any sample in (t, t + {a.horizon:g} s]",
            "rows": len(all_rows), "rows_qos_ok": len(ok), "positives_qos_ok": sum(r["y"] for r in ok),
            "onsets": sum(r["onset"] for r in all_rows), "sources": sources}
    with open(os.path.join(out_dir, f"{name}.json"), "w") as f:
        json.dump(meta, f, indent=1)
    print(f"--- {csv_path}: {len(all_rows)} rows, {len(ok)} with QoS ok, "
          f"{meta['positives_qos_ok']} positive; {meta['onsets']} breach onsets")


if __name__ == "__main__":
    main()
