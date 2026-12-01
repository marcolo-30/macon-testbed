#!/usr/bin/env python3
"""Calibrate the cost-based return home: replay placement (home vs away) on saved runs.

Extends ml/simulate_policy.py, which only counts decisions, with a simple model of
where the component is and what that costs. For every saved run (rows every 5 s,
recorded with the component at home, i.e. without agent):

  at home   QoS = the recorded QoS (what really happened at home)
  away      QoS = 1: the away node (cloud, `--away-capacity` cores) absorbs the load
  move      `--downtime-s` of violation, `w_mig` each, `--cooldown-s` before the next decision

Policies: leave home by the reactive rule, the trend or the tree (p >= p_min, one
move per alarm, re-armed after every move); come back by the old rule
(return_mode "rule": QoS >= 0.95 for 6 cycles, after min_dwell_s, and the load fits
in 60 % of home) or by cost (return_mode "cost", agent/placement_cost.py; P(breach
at home) from the tree, or from "does the 5-min peak load fit" for the others).

Per run: SLO violation seconds, migrations, resource (tier price x cores x s,
cores = offered load), and J = w_slo x violation + w_mig x migrations + w_res x
resource, the cost the agent minimises. Trees are out-of-run (never saw the run
they act on). The model of "away" is optimistic (no network, no restore time
beyond downtime): compare policies with each other.

  python ml/simulate_placement.py --data results/ml/<dataset>.csv --model <model.pkl> [--policies passive]
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "agent"))
sys.path.insert(0, HERE)
import placement_cost  # noqa: E402
import predict_features as pf  # noqa: E402
from predict_tree import load_model  # noqa: E402
from simulate_policy import oof_models, proba_of  # noqa: E402
from train_tree import STEP, load  # noqa: E402

PRICE = {"edge": 1.0, "fog": 2.0, "cloud": 4.0}


def simulate(seq, probs, a, leave, back, w_res, horizon_s):
    """One run. leave: reactive|trend|tree; back: rule|cost. Returns totals."""
    at_home, armed, streak, below, healthy = True, True, 0, 0, 0
    blocked_until, arrived = float("-inf"), float("-inf")
    viol = res = 0.0
    moves = 0
    peak = []
    w = {"w_slo": a.w_slo, "w_mig": a.w_mig, "w_res": w_res, "downtime_s": a.downtime_s}
    for r in seq:
        t = r["t_s"]
        cores = max(0.1, r["offered_now_cores"] or 0.0)
        peak = [(tt, v) for tt, v in peak if tt > t - 300] + [(t, cores)]
        demand = max(v for _, v in peak) * 1.1
        qos = r["qos"] if at_home else 1.0
        viol += STEP if qos < a.qos_min else 0.0
        res += PRICE["fog" if at_home else "cloud"] * cores * STEP
        below = below + 1 if qos < a.qos_min else 0
        healthy = healthy + 1 if qos >= 0.95 else 0
        if t < blocked_until:
            continue
        p_home = probs[t]
        if at_home:
            go = False
            if leave != "reactive" and qos >= a.qos_min:
                if leave == "tree":
                    fire, clear = p_home >= a.p_min, p_home < 0.3
                else:
                    proj = pf.trend_projection(r, 30, 60)
                    fire, clear = proj < a.qos_min, proj >= a.qos_min + 0.05
                if not armed and clear:
                    armed = True
                streak = streak + 1 if fire else 0
                go = fire and armed and streak >= 1
            if not go and below >= a.sustain:
                go = True
            if go:
                at_home, moves, armed, streak, below = False, moves + 1, False, 0, 0
                viol += a.downtime_s
                blocked_until, arrived = t + a.cooldown_s, t
                armed = True                              # re-armed: new placement
            continue
        if t - arrived < a.min_dwell_s:
            continue
        if back == "rule":
            go = healthy >= 6 and cores < 0.6 * a.home_capacity
        else:
            fits = demand <= a.home_capacity - a.home_other
            if leave == "tree":
                p_breach_home = 0.0 if fits else p_home     # as proactive_tree.breach_prob
            else:
                p_breach_home = 0.0 if fits else 1.0
            d = placement_cost.compare(here={"price": PRICE["cloud"], "p_breach": 0.0},
                                       home={"price": PRICE["fog"], "p_breach": p_breach_home},
                                       cores=demand / 1.1, horizon_s=horizon_s, **w)
            go = d["go"]
        if go:
            at_home, moves, below, healthy = True, moves + 1, 0, 0
            viol += a.downtime_s
            blocked_until, arrived = t + a.cooldown_s, t
            armed = True
    return viol, moves, res


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", required=True)
    ap.add_argument("--model", required=True, help="deployed model: its depth / min leaf for the out-of-run trees")
    ap.add_argument("--policies", default="passive")
    ap.add_argument("--p-min", type=float, default=0.7)
    ap.add_argument("--sustain", type=int, default=3)
    ap.add_argument("--min-dwell-s", type=float, default=60.0)
    ap.add_argument("--cooldown-s", type=float, default=25.0)
    ap.add_argument("--downtime-s", type=float, default=5.0)
    ap.add_argument("--home-capacity", type=float, default=2.0)
    ap.add_argument("--home-other", type=float, default=0.2, help="CPU of the rest of home (cores)")
    ap.add_argument("--w-slo", type=float, default=1.0)
    ap.add_argument("--w-mig", type=float, default=10.0)
    ap.add_argument("--w-res", type=float, nargs="+", default=[0.01, 0.02, 0.05])
    ap.add_argument("--horizon-s", type=float, nargs="+", default=[60.0, 120.0, 300.0])
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    meta = json.load(open(os.path.splitext(a.data)[0] + ".json"))
    a.qos_min = float(meta["qos_min"])
    names = list(pf.FEATURE_NAMES)
    rows = load(a.data)
    deployed = load_model(a.model)
    trained = getattr(deployed, "bundle", getattr(deployed, "model", {})).get("trained", {})
    models = oof_models(rows, names, int(trained.get("max_depth", 3)), int(trained.get("min_samples_leaf", 20)))
    wanted = None if a.policies == "all" else set(a.policies.split(","))
    runs = {}
    for r in rows:
        if wanted is None or r["policy"] in wanted:
            runs.setdefault(r["run"], []).append(r)
    probs = {run: dict(zip((r["t_s"] for r in seq), proba_of(models[run], seq, names))) for run, seq in runs.items()}
    n = len(runs)
    print(f"{n} runs ({a.policies}); away = cloud, home = fog ({a.home_capacity:g} cores); "
          f"w_slo {a.w_slo:g}, w_mig {a.w_mig:g}; tree p_min {a.p_min:g}")

    table = []
    for w_res in a.w_res:
        arms = [("none", None, None, None), ("reactive + rule", "reactive", "rule", None)]
        for T in a.horizon_s:
            arms.append((f"reactive + cost T{T:g}", "reactive", "cost", T))
        arms.append(("trend + rule", "trend", "rule", None))
        for T in a.horizon_s:
            arms.append((f"trend + cost T{T:g}", "trend", "cost", T))
        arms.append(("tree + rule", "tree", "rule", None))
        for T in a.horizon_s:
            arms.append((f"tree + cost T{T:g}", "tree", "cost", T))
        for name, leave, back, T in arms:
            v = m = res = 0.0
            for run, seq in runs.items():
                if leave is None:
                    vi = sum(STEP for r in seq if r["qos"] < a.qos_min)
                    mi, ri = 0, sum(PRICE["fog"] * max(0.1, r["offered_now_cores"] or 0) * STEP for r in seq)
                else:
                    vi, mi, ri = simulate(seq, probs[run], a, leave, back, w_res, T)
                v, m, res = v + vi, m + mi, res + ri
            J = a.w_slo * v + a.w_mig * m + w_res * res
            table.append({"w_res": w_res, "policy": name, "violation_s": round(v / n, 1),
                          "migrations": round(m / n, 1), "resource": round(res / n),
                          "J": round(J / n, 1)})

    print("\n| w_res | Policy | SLO violation (s/run) | Migrations/run | Resource (units/run) | J/run |")
    print("|---|---|---|---|---|---|")
    for row in table:
        print(f"| {row['w_res']:g} | {row['policy']} | {row['violation_s']:g} | {row['migrations']:g} | "
              f"{row['resource']:g} | {row['J']:g} |")
    out = a.out or os.path.splitext(a.data)[0] + f"-placement-{a.policies.replace(',', '+')}.json"
    with open(out, "w") as f:
        json.dump({"args": {k: v for k, v in vars(a).items()}, "runs": sorted(runs), "table": table}, f, indent=1)
    print(f"--- {out}")


if __name__ == "__main__":
    main()
