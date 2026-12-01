#!/usr/bin/env python3
"""What would the proactive policies have done? Offline replay of their decision loop.

For every saved run of the dataset (ml/build_dataset.py, one row every 5 s = one
agent cycle), the WHEN logic of the policies is replayed cycle by cycle:

  reactive         qos_threshold: act after `sustain` cycles with QoS < qos_min
  proactive_trend  QoS projection (last 30 s, 60 s ahead) < qos_min for `confirm`
                   cycles, re-armed when the projection is >= qos_min + 0.05
  proactive_tree   P(breach within H) >= p_min for `confirm` cycles, re-armed
                   when P < rearm_p; the tree that scores run R was trained on
                   the other runs only (leave-one-run-out), with the settings
                   of the deployed model
Both proactive policies keep the reactive rule as a fallback, and every action
is followed by a cooldown (COOLDOWN_S of the agent + the migration time), as in
the agent.

The replay cannot know how the QoS would have changed after a migration, so it
counts decisions, not outcomes: how many migrations each policy starts, how many
proactive ones precede a real breach (QoS < qos_min within H: "useful"), how many
do not ("false", per hour of good QoS), and how many breach onsets get a
proactive action before them (and how early). Use passive runs (default) so the
future was not changed by an agent.

Run in the pinned training image (ml/train.sh does the same):
  python ml/simulate_policy.py --data results/ml/onco-h30.csv [--policies passive]
"""
import argparse
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "agent"))
sys.path.insert(0, HERE)
import predict_features as pf  # noqa: E402
from predict_tree import load_model  # noqa: E402
from train_tree import STEP, load, make_tree, matrix  # noqa: E402

FRESH_S = 30.0


def oof_models(rows, names, depth, leaf):
    """run -> tree trained on every other run (QoS-ok rows)."""
    models = {}
    for run in sorted({r["run"] for r in rows}):
        train = [r for r in rows if r["run"] != run and r["qos_ok"]]
        models[run] = make_tree(depth, leaf).fit(matrix(train, names), [int(r["y"]) for r in train])
    return models


def proba_of(model, rows, names):
    pos = list(model.classes_).index(1) if 1 in model.classes_ else None
    if pos is None:
        return [0.0] * len(rows)
    return [float(p[pos]) for p in model.predict_proba(matrix(rows, names))]


def simulate(seq, predictor, qos_min, sustain, confirm, cooldown_s, horizon):
    """seq: rows of one run in time order. predictor(row) -> (fire, clear) or None.
    Returns the list of actions (t, kind, useful)."""
    actions, armed, streak, below, blocked_until, prev_t = [], True, 0, 0, float("-inf"), None
    for r in seq:
        t = r["t_s"]
        if prev_t is not None and abs(t - prev_t - STEP) > 1e-6:      # gap: the agent restarts counting
            streak, below = 0, 0
        prev_t = t
        below = below + 1 if not r["qos_ok"] else 0
        if t < blocked_until:
            continue
        action = None
        if r["qos_ok"] and predictor is not None:
            fire, clear = predictor(r)
            if not armed and clear:
                armed = True
            streak = streak + 1 if fire else 0
            if fire and armed and streak >= confirm:
                action, armed, streak = "proactive", False, 0
        else:
            streak = 0
        if action is None and below >= sustain:
            action, below = "reactive", 0
        if action:
            useful = r["y"] == 1 if action == "proactive" else True
            actions.append((t, action, useful))
            blocked_until = t + cooldown_s
    return actions


def summarize(name, runs, acts, horizon):
    n_runs = len(runs)
    pro = [a for v in acts.values() for a in v if a[1] == "proactive"]
    rea = [a for v in acts.values() for a in v if a[1] == "reactive"]
    useful = sum(1 for a in pro if a[2])
    ok_hours = sum(STEP for seq in runs.values() for r in seq if r["qos_ok"]) / 3600.0
    onsets = early = 0
    leads = []
    for run, seq in runs.items():
        times = [a[0] for a in acts[run] if a[1] == "proactive"]
        for r in seq:
            if not (r["onset"] and r["healthy_before_s"] >= FRESH_S):
                continue
            onsets += 1
            o = r["t_s"]
            lo = max(o - horizon, o - r["healthy_before_s"] + STEP)
            before = [t for t in times if lo <= t < o]
            if before:
                early += 1
                leads.append(o - before[0])
    return {"policy": name,
            "migrations_per_run": round((len(pro) + len(rea)) / n_runs, 1),
            "proactive_per_run": round(len(pro) / n_runs, 1),
            "reactive_per_run": round(len(rea) / n_runs, 1),
            "proactive_useful_pct": round(100.0 * useful / len(pro), 1) if pro else None,
            "proactive_false_per_h": round((len(pro) - useful) / ok_hours, 1) if ok_hours else None,
            "onsets": onsets,
            "onsets_preceded_pct": round(100.0 * early / onsets, 1) if onsets else None,
            "lead_median_s": statistics.median(leads) if leads else None}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", required=True, help="dataset CSV (its .json next to it)")
    ap.add_argument("--model", default=None, help="deployed model (.pkl or .json): its settings "
                    "(depth, min leaf) are used for the leave-one-run-out trees, and it is also "
                    "replayed in-sample for reference (default ml/models/onco-tree-h<H>.pkl)")
    ap.add_argument("--policies", default="passive", help="runs to replay, by policy column "
                    "(comma list, or 'all')")
    ap.add_argument("--sustain", type=int, default=3)
    ap.add_argument("--cooldown-s", type=float, default=25.0, help="COOLDOWN_S (20) + migration time (~5 s)")
    ap.add_argument("--out", default=None, help="JSON with every row of the table (default next to the data)")
    a = ap.parse_args()

    meta = json.load(open(os.path.splitext(a.data)[0] + ".json"))
    horizon, qos_min = float(meta["horizon_s"]), float(meta["qos_min"])
    names = list(pf.FEATURE_NAMES)
    rows = load(a.data)
    model_path = a.model or os.path.join(HERE, "models", f"onco-tree-h{int(horizon)}.pkl")
    deployed = load_model(model_path)
    trained = getattr(deployed, "bundle", getattr(deployed, "model", {})).get("trained", {})
    depth, leaf = int(trained.get("max_depth", 3)), int(trained.get("min_samples_leaf", 20))

    models = oof_models(rows, names, depth, leaf)          # trained on every policy's runs
    wanted = None if a.policies == "all" else set(a.policies.split(","))
    runs = {}
    for r in rows:
        if wanted is None or r["policy"] in wanted:
            runs.setdefault(r["run"], []).append(r)
    if not runs:
        sys.exit(f"ABORTED: no runs with policy in {a.policies}")
    oof = {run: dict(zip((r["t_s"] for r in seq), proba_of(models[run], seq, names))) for run, seq in runs.items()}
    print(f"{len(runs)} runs ({a.policies}), horizon {horizon:g} s, tree depth {depth}, min leaf {leaf}, "
          f"cooldown {a.cooldown_s:g} s, model {os.path.basename(model_path)}")

    table = []

    def run_all(name, make_predictor, confirm=1):
        acts = {run: simulate(seq, make_predictor(run), qos_min, a.sustain, confirm, a.cooldown_s, horizon)
                for run, seq in runs.items()}
        table.append(summarize(name, runs, acts, horizon))

    run_all("reactive (qos_threshold)", lambda run: None)
    for conf in (1, 2):
        def trend(run):
            def f(r):
                proj = pf.trend_projection(r, 30, 60)
                return proj < qos_min, proj >= qos_min + 0.05
            return f
        run_all(f"proactive_trend W30 A60 confirm {conf}", trend, conf)
    for p_min in (0.5, 0.6, 0.7):
        for conf in (1, 2, 3):
            def tree(run, p_min=p_min):
                probs = oof[run]
                return lambda r: (probs[r["t_s"]] >= p_min, probs[r["t_s"]] < 0.3)
            run_all(f"proactive_tree p>={p_min:g} confirm {conf} (out-of-run)", tree, conf)

    def deployed_tree(run):            # the .pkl itself, in-sample (optimistic reference)
        return lambda r: (lambda p: (p >= 0.5, p < 0.3))(deployed.predict_proba({n: r[n] for n in names}))
    run_all(f"proactive_tree p>=0.5 confirm 1 ({os.path.basename(model_path)}, in-sample)", deployed_tree, 1)

    cols = [("policy", "Policy"), ("migrations_per_run", "Migrations/run"),
            ("proactive_per_run", "Proactive/run"), ("reactive_per_run", "Reactive/run"),
            ("proactive_useful_pct", "Proactive before a real breach (%)"),
            ("proactive_false_per_h", "False proactive /h"),
            ("onsets_preceded_pct", "Breaches with a proactive move before (%)"),
            ("lead_median_s", "Median lead (s)")]
    print("\n| " + " | ".join(h for _, h in cols) + " |")
    print("|" + "---|" * len(cols))
    for row in table:
        print("| " + " | ".join("-" if row[k] is None else f"{row[k]:g}" if isinstance(row[k], (int, float))
                               else str(row[k]) for k, _ in cols) + " |")
    print(f"\nbreach onsets evaluated: {table[0]['onsets']}")
    out = a.out or os.path.splitext(a.data)[0] + f"-simulation-{a.policies.replace(',', '+')}.json"
    with open(out, "w") as f:
        json.dump({"data": a.data, "model": model_path, "runs": sorted(runs), "horizon_s": horizon,
                   "cooldown_s": a.cooldown_s, "sustain": a.sustain, "table": table}, f, indent=1)
    print(f"--- {out}")


if __name__ == "__main__":
    main()
