#!/usr/bin/env python3
"""Train and evaluate the breach predictor (decision tree) against two baselines.

Predictors, all evaluated on the dataset of ml/build_dataset.py:
  reactive  QoS < qos_min for 3 consecutive cycles (what qos_threshold does today)
  trend     QoS now + slope over the last W s x A s < qos_min (proactive_trend),
            for W in {30, 60}, A in {30, 60}
  tree      decision tree on the features, P(breach within H) >= p (proactive_tree)
Each may require `confirm` consecutive cycles before it fires.

Validation: leave-one-run-out (the tree is trained on the other runs, so no
5-s window of a run is ever used to predict the same run). The tree learns only
from rows where QoS is still >= qos_min (before a breach: the proactive task);
once QoS is below, the reactive rule takes over, so the proactive arms are
"trend/tree OR reactive".

Metrics:
  row level (rows with QoS ok): precision, recall, F1 of "breach within H"
  event level: breach onsets after >= 30 s of good QoS; an onset is caught early
    if the predictor fired in [onset - H, onset) after the previous breach;
    lead = onset - first alarm (negative = after the breach started, e.g. the
    reactive rule fires 10 s after); false alarms = alarm episodes (rising edges)
    with no breach in the next H, per hour.

Outputs: the tree trained on all runs as a pickle (.pkl, joblib; what the agent
loads by default) and as JSON (agent/predict_tree.py format, pure Python), both
checked to give the same probabilities, a JSON report, and a Markdown table.

Run (pinned image and deps, see ml/README.md):
  python ml/train_tree.py --data results/ml/onco-h60.csv --model ml/models/onco-tree-h60.json
"""
import argparse
import csv
import json
import os
import statistics
import sys

import numpy as np
from sklearn.tree import DecisionTreeClassifier

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "agent"))
import predict_features as pf  # noqa: E402
from predict_tree import FORMAT, PKL_FORMAT, TreeModel, load_model  # noqa: E402

STEP = 5.0
FRESH_S = 30.0          # an onset counts as an event after >= 30 s of good QoS
LATE_S = 60.0           # alarms up to 60 s after the onset still count as detection


def load(path):
    rows = list(csv.DictReader(open(path)))
    for r in rows:
        for k, v in r.items():
            if k in ("run", "policy", "node"):
                continue
            r[k] = float(v) if v != "" else None
    rows.sort(key=lambda r: (r["run"], r["t_s"]))
    return rows


def confirm(rows, raw, n):
    """Alarm only when raw held for n consecutive cycles (5 s apart, same run)."""
    out, streak = [], 0
    for i, r in enumerate(rows):
        contiguous = i and rows[i - 1]["run"] == r["run"] and abs(r["t_s"] - rows[i - 1]["t_s"] - STEP) < 1e-6
        streak = (streak + 1 if contiguous else 1) if raw[i] else 0
        out.append(streak >= n)
    return out


def row_metrics(rows, alarm):
    tp = fp = fn = 0
    for r, a in zip(rows, alarm):
        if not r["qos_ok"]:
            continue
        y = r["y"] == 1
        tp += a and y
        fp += a and not y
        fn += (not a) and y
    p = tp / (tp + fp) if tp + fp else 0.0
    rc = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * p * rc / (p + rc) if p + rc else 0.0
    return {"precision": round(p, 3), "recall": round(rc, 3), "f1": round(f1, 3),
            "tp": tp, "fp": fp, "fn": fn}


def event_metrics(rows, alarm, horizon):
    by_run = {}
    for r, a in zip(rows, alarm):
        by_run.setdefault(r["run"], []).append((r, a))
    leads, early, caught, onsets, false_eps, episodes = [], 0, 0, 0, 0, 0
    for seq in by_run.values():
        times = [r["t_s"] for r, _ in seq]
        for i, (r, a) in enumerate(seq):
            prev_a = i and seq[i - 1][1] and abs(times[i] - times[i - 1] - STEP) < 1e-6
            if a and not prev_a:
                episodes += 1
                false_eps += r["y"] == 0
            if not (r["onset"] and r["healthy_before_s"] >= FRESH_S):
                continue
            onsets += 1
            o = r["t_s"]
            lo = max(o - horizon, o - r["healthy_before_s"] + STEP)   # after the previous breach
            fired = [t for (q, b), t in zip(seq, times) if b and lo <= t <= o + LATE_S]
            if fired:
                caught += 1
                lead = o - fired[0]
                leads.append(lead)
                early += lead > 0
    hours = sum(STEP for r in rows if r["qos_ok"]) / 3600.0
    return {"onsets": onsets, "early_pct": round(100.0 * early / onsets, 1) if onsets else None,
            "caught_pct": round(100.0 * caught / onsets, 1) if onsets else None,
            "lead_median_s": statistics.median(leads) if leads else None,
            "lead_p25_s": float(np.percentile(leads, 25)) if leads else None,
            "lead_p75_s": float(np.percentile(leads, 75)) if leads else None,
            "alarm_episodes": episodes, "false_alarms": false_eps,
            "false_alarms_per_h": round(false_eps / hours, 1) if hours else None}


def matrix(rows, names):
    return np.array([[r[n] for n in names] for r in rows], dtype=float)


def make_tree(depth, leaf):
    return DecisionTreeClassifier(max_depth=depth, min_samples_leaf=leaf, random_state=0)


def oof_proba(rows, names, depth, leaf):
    """Leave-one-run-out probabilities for every row (QoS-ok rows train the tree)."""
    proba = [0.0] * len(rows)
    runs = sorted({r["run"] for r in rows})
    for run in runs:
        train = [r for r in rows if r["run"] != run and r["qos_ok"]]
        model = make_tree(depth, leaf).fit(matrix(train, names), [int(r["y"]) for r in train])
        test = [i for i, r in enumerate(rows) if r["run"] == run]
        p = model.predict_proba(matrix([rows[i] for i in test], names))
        pos = list(model.classes_).index(1) if 1 in model.classes_ else None
        for i, pi in zip(test, p):
            proba[i] = float(pi[pos]) if pos is not None else 0.0
    return proba


def export(model, names, horizon, qos_min, meta):
    t = model.tree_
    pos = list(model.classes_).index(1)
    nodes = []
    for i in range(t.node_count):
        if t.children_left[i] == -1:
            v = t.value[i][0]
            nodes.append({"leaf": True, "p": round(float(v[pos] / v.sum()), 4), "n": int(t.n_node_samples[i])})
        else:
            nodes.append({"feature": names[t.feature[i]], "threshold": float(t.threshold[i]),
                          "left": int(t.children_left[i]), "right": int(t.children_right[i])})
    return {"format": FORMAT, "features": list(names), "horizon_s": horizon, "qos_min": qos_min,
            "nodes": nodes, "trained": meta}


def save_pickle(estimator, names, horizon, qos_min, meta, path):
    """The fitted scikit-learn tree plus what the agent needs to use it."""
    import joblib
    import numpy
    import sklearn
    bundle = {"format": PKL_FORMAT, "estimator": estimator, "features": list(names),
              "horizon_s": horizon, "qos_min": qos_min, "trained": meta,
              "versions": {"scikit-learn": sklearn.__version__, "numpy": numpy.__version__,
                           "joblib": joblib.__version__}}
    joblib.dump(bundle, path)


def rules(model_json):
    """Leaves as plain-language rules, highest probability first."""
    out, nodes = [], model_json["nodes"]

    def walk(i, bounds):
        n = nodes[i]
        if n.get("leaf"):
            conds = []
            for f, (lo, hi) in bounds.items():
                if lo is not None and hi is not None:
                    conds.append(f"{lo:.3g} < {f} <= {hi:.3g}")
                elif lo is not None:
                    conds.append(f"{f} > {lo:.3g}")
                else:
                    conds.append(f"{f} <= {hi:.3g}")
            out.append((n["p"], n["n"], " AND ".join(conds) or "always"))
            return
        f, th = n["feature"], n["threshold"]
        lo, hi = bounds.get(f, (None, None))
        walk(n["left"], {**bounds, f: (lo, th if hi is None else min(hi, th))})
        walk(n["right"], {**bounds, f: (th if lo is None else max(lo, th), hi)})

    walk(0, {})
    return sorted(out, key=lambda x: -x[0])


def fmt(v):
    return "-" if v is None else (f"{v:g}" if isinstance(v, (int, float)) else str(v))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", required=True, help="CSV from ml/build_dataset.py (its .json next to it)")
    ap.add_argument("--model", required=True, help="output tree JSON")
    ap.add_argument("--report", default=None, help="output report JSON (default: next to --model)")
    ap.add_argument("--pkl", default=None, help="output pickle (default: --model with .pkl)")
    ap.add_argument("--depth", type=int, default=3)
    ap.add_argument("--min-leaf", type=int, default=20)
    ap.add_argument("--p", type=float, default=0.5, help="tree alarm when P(breach) >= p")
    ap.add_argument("--sustain", type=int, default=3, help="reactive rule: cycles below qos_min")
    a = ap.parse_args()

    meta = json.load(open(os.path.splitext(a.data)[0] + ".json"))
    horizon, qos_min = float(meta["horizon_s"]), float(meta["qos_min"])
    names = list(pf.FEATURE_NAMES)
    if list(meta["features"]) != names:
        sys.exit("ABORTED: dataset features differ from agent/predict_features.py: rebuild the dataset")
    rows = load(a.data)
    ok = [r for r in rows if r["qos_ok"]]
    print(f"rows {len(rows)}, QoS-ok rows {len(ok)}, positives {sum(r['y'] for r in ok):g}, "
          f"runs {len({r['run'] for r in rows})}")

    reactive = [r["below_n"] >= a.sustain for r in rows]
    results = {}

    def add(name, raw, conf):
        alarm = confirm(rows, raw, conf)
        both = [x or y for x, y in zip(alarm, reactive)]
        results[name] = {"confirm": conf, "rows": row_metrics(rows, alarm),
                         "events_alone": event_metrics(rows, alarm, horizon),
                         "events_with_reactive": event_metrics(rows, both, horizon)}

    results["reactive"] = {"confirm": a.sustain, "rows": row_metrics(rows, reactive),
                           "events_alone": event_metrics(rows, reactive, horizon),
                           "events_with_reactive": event_metrics(rows, reactive, horizon)}
    for w in (30, 60):
        for ahead in (30, 60):
            raw = [bool(r["qos_ok"]) and pf.trend_projection(r, w, ahead) < qos_min for r in rows]
            for conf in (1, 2):
                add(f"trend W{w} A{ahead} c{conf}", raw, conf)
    sens = {}
    for depth in sorted({2, 3, 4, a.depth}):
        proba = oof_proba(rows, names, depth, a.min_leaf)
        for p_min in sorted({0.3, 0.5, 0.7, a.p}):
            for conf in (1, 2):
                raw = [bool(r["qos_ok"]) and p >= p_min for r, p in zip(rows, proba)]
                name = f"tree d{depth} p{p_min:g} c{conf}"
                add(name, raw, conf)
                if depth != a.depth or p_min != a.p:
                    sens[name] = results.pop(name)

    # Final tree on every run, exported and checked against scikit-learn.
    final = make_tree(a.depth, a.min_leaf).fit(matrix(ok, names), [int(r["y"]) for r in ok])
    model_json = export(final, names, horizon, qos_min, {
        "dataset": meta["dataset"], "dataset_sha_git": meta.get("git_sha"),
        "runs": [s["run"] for s in meta["sources"]], "rows": len(ok),
        "positives": int(sum(r["y"] for r in ok)), "max_depth": a.depth,
        "min_samples_leaf": a.min_leaf, "p_threshold": a.p, "sklearn": __import__("sklearn").__version__})
    tm = TreeModel(model_json)
    sk = final.predict_proba(matrix(rows, names))[:, list(final.classes_).index(1)]
    worst = max(abs(tm.predict_proba({n: r[n] for n in names}) - p) for r, p in zip(rows, sk))
    if worst > 1e-3:
        sys.exit(f"ABORTED: pure-Python tree differs from scikit-learn by {worst}")
    os.makedirs(os.path.dirname(os.path.abspath(a.model)), exist_ok=True)
    with open(a.model, "w") as f:
        json.dump(model_json, f, indent=1)
    pkl = a.pkl or os.path.splitext(a.model)[0] + ".pkl"
    save_pickle(final, names, horizon, qos_min, model_json["trained"], pkl)
    loaded = load_model(pkl)
    pairs = [(loaded.predict_proba({n: r[n] for n in names}), tm.predict_proba({n: r[n] for n in names}))
             for r in rows]
    worst_pkl = max(abs(x - y) for x, y in pairs)
    if worst_pkl > 1e-4:                       # the JSON keeps leaf p rounded to 4 decimals
        sys.exit(f"ABORTED: pickle and JSON trees differ by {worst_pkl}")
    for p_min in (0.3, 0.5, 0.6, 0.7, a.p):
        if any((x >= p_min) != (y >= p_min) for x, y in pairs):
            sys.exit(f"ABORTED: pickle and JSON trees decide differently at p_min {p_min}")
    importances = sorted(((float(v), n) for v, n in zip(final.feature_importances_, names) if v > 0), reverse=True)
    report = {"dataset": meta["dataset"], "horizon_s": horizon, "qos_min": qos_min,
              "rows": len(rows), "rows_qos_ok": len(ok), "positives_qos_ok": int(sum(r["y"] for r in ok)),
              "runs": len({r["run"] for r in rows}), "cv": "leave-one-run-out",
              "tree": {"depth": a.depth, "min_samples_leaf": a.min_leaf, "p": a.p,
                       "leaves": sum(1 for n in model_json["nodes"] if n.get("leaf")),
                       "importances": {n: round(v, 3) for v, n in importances},
                       "rules": [{"p": p, "n": n, "if": c} for p, n, c in rules(model_json)],
                       "max_abs_diff_vs_sklearn": worst, "pkl": os.path.basename(pkl),
                       "max_abs_diff_pkl_vs_json": worst_pkl},
              "results": results, "tree_sensitivity": sens}
    report_path = a.report or os.path.splitext(a.model)[0] + "-report.json"
    with open(report_path, "w") as f:
        json.dump(report, f, indent=1)

    print("\n| Predictor | Precision | Recall | F1 | Onsets caught early (%) | Median lead (s) [p25, p75] "
          "| + reactive: caught (%) | False alarms /h |")
    print("|---|---|---|---|---|---|---|---|")
    for name, res in {**results, **sens}.items():
        rm, ev, both = res["rows"], res["events_alone"], res["events_with_reactive"]
        print(f"| {name} | {rm['precision']} | {rm['recall']} | {rm['f1']} | {fmt(ev['early_pct'])} | "
              f"{fmt(ev['lead_median_s'])} [{fmt(ev['lead_p25_s'])}, {fmt(ev['lead_p75_s'])}] | "
              f"{fmt(both['caught_pct'])} | {fmt(both['false_alarms_per_h'])} |")
    print(f"\nonsets evaluated: {results['reactive']['events_alone']['onsets']}")
    print(f"\ntree (depth {a.depth}, {report['tree']['leaves']} leaves), importances: {report['tree']['importances']}")
    for p, n, c in rules(model_json):
        print(f"  P={p:.2f} n={n:4d}  IF {c}")
    print(f"\n--- {a.model}, {report_path}")


if __name__ == "__main__":
    main()
