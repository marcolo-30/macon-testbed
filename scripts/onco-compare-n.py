#!/usr/bin/env python3
"""onco-pipeline: paired comparison over seeds (results/<A>-s<seed>/onco-summary.json vs <B>).

  A, B  run prefixes, e.g. A=onco-n10-passive B=onco-n10-qos_threshold
  -> results/onco-compare-<A>-vs-<B>-n.png / .pdf / .json, and a table on stdout
Exact Wilcoxon signed-rank (same code as scripts/compare-runs.py). Runs in tools/plot.
"""
import glob
import importlib.util
import json
import os
import re
import statistics
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

spec = importlib.util.spec_from_file_location("cr", os.path.join("scripts", "compare-runs.py"))
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)

TEXT, TEXT_2, GRID = "#191919", "#666666", "#e6e6e6"
COLOR_A, COLOR_B = "#8c8c8c", "#257de0"
# (key, title, higher is better)
METRICS = [("qos_mean", "mean app QoS", True),
           ("qos_below_0_8_s", "time with QoS < 0.8 (s)", False),
           ("e2e_p95_s", "study-to-alert p95 (s)", False)]


def by_seed(prefix):
    out = {}
    for path in glob.glob(os.path.join("results", f"{prefix}-s*", "onco-summary.json")):
        m = re.fullmatch(rf"{re.escape(prefix)}-s(\d+)", os.path.basename(os.path.dirname(path)))
        if m:
            out[int(m.group(1))] = json.load(open(path))
    return out


def main():
    a, b = os.environ.get("A"), os.environ.get("B")
    if not (a and b):
        sys.exit("ABORTED: set A and B")
    ra, rb = by_seed(a), by_seed(b)
    seeds = sorted(set(ra) & set(rb))
    if not seeds:
        sys.exit("ABORTED: no common seeds")
    stats = {}
    for key, title, higher in METRICS:
        pairs = [(float(ra[s][key]), float(rb[s][key])) for s in seeds]
        diffs = [y - x for x, y in pairs]
        w, p_less, p_two = cr.wilcoxon_exact([-d for d in diffs] if higher else diffs)
        sd = lambda v: statistics.stdev(v) if len(v) > 1 else 0.0
        stats[key] = {"A_mean": statistics.mean(x for x, _ in pairs), "A_sd": sd([x for x, _ in pairs]),
                      "B_mean": statistics.mean(y for _, y in pairs), "B_sd": sd([y for _, y in pairs]),
                      "B_better_seeds": sum(1 for d in diffs if (d > 0 if higher else d < 0)),
                      "p_one_sided_B_better": p_less, "p_two_sided": p_two,
                      "per_seed": {s: {"A": x, "B": y} for s, (x, y) in zip(seeds, pairs)}}
    extra = {
        "migrations_B": statistics.mean(len(rb[s]["migrations"]) for s in seeds),
        "state_mib_B": statistics.mean(rb[s]["state_mib"]["save"] for s in seeds),
        "lost_A": sum(ra[s]["studies"]["lost"] for s in seeds),
        "lost_B": sum(rb[s]["studies"]["lost"] for s in seeds),
        "ready_s_B": statistics.mean(m["ready_s"] for s in seeds for m in rb[s]["migrations"]
                                     if m.get("ready_s") is not None) if any(rb[s]["migrations"] for s in seeds) else None,
    }
    out = os.path.join("results", f"onco-compare-{a}-vs-{b}-n")
    json.dump({"A": a, "B": b, "seeds": seeds, "stats": stats, "extra": extra,
               "test": "exact Wilcoxon signed-rank, paired by seed"}, open(out + ".json", "w"), indent=1)

    plt.rcParams.update({"font.size": 8.5, "axes.edgecolor": TEXT_2, "axes.labelcolor": TEXT,
                         "xtick.color": TEXT_2, "ytick.color": TEXT_2, "axes.linewidth": 0.6})
    fig, axes = plt.subplots(1, 3, figsize=(7, 3.0), gridspec_kw={"wspace": 0.5})
    for ax, (key, title, higher) in zip(axes, METRICS):
        st = stats[key]
        for s in seeds:
            x, y = st["per_seed"][s]["A"], st["per_seed"][s]["B"]
            ax.plot([0, 1], [x, y], color=GRID, lw=1.2, zorder=1)
            ax.scatter([0, 1], [x, y], s=14, c=[COLOR_A, COLOR_B], zorder=2, linewidths=0)
        for x, m, c in ((0, st["A_mean"], COLOR_A), (1, st["B_mean"], COLOR_B)):
            ax.plot([x - 0.18, x + 0.18], [m, m], color=c, lw=2.4, solid_capstyle="round", zorder=3)
        ax.set_xticks([0, 1], ["no agent", "agent"])
        ax.set_xlim(-0.45, 1.45)
        if key != "qos_mean":
            ax.set_ylim(bottom=0)
        ax.set_title(title, fontsize=8.5, loc="left", color=TEXT)
        ax.annotate(f"better {st['B_better_seeds']}/{len(seeds)}\np={st['p_two_sided']:.3f} (2-sided)",
                    (1, 0.02), xycoords="axes fraction", ha="right", va="bottom", fontsize=7, color=TEXT_2)
        ax.grid(axis="y", color=GRID, linewidth=0.6)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
    fig.text(0.125, 1.0, f"onco-pipeline, onoff-long, seeds {seeds[0]}-{seeds[-1]} (n={len(seeds)}), paired; "
             f"agent = qos_threshold ({extra['migrations_B']:.1f} migrations, "
             f"{extra['state_mib_B']:.0f} MiB of state moved per run)", fontsize=8, color=TEXT_2)
    for ext in ("png", "pdf"):
        fig.savefig(f"{out}.{ext}", dpi=200, bbox_inches="tight")

    print(f"--- n={len(seeds)} seeds {seeds}: A={a}  B={b}")
    for key, title, _ in METRICS:
        st = stats[key]
        print(f"    {title:<26} A {st['A_mean']:7.2f}±{st['A_sd']:<6.2f} B {st['B_mean']:7.2f}±{st['B_sd']:<6.2f} "
              f"B better {st['B_better_seeds']}/{len(seeds)}  p1={st['p_one_sided_B_better']:.4f} p2={st['p_two_sided']:.4f}")
    print(f"    extra: {json.dumps(extra)}")
    print(f"--- {out}.png / .pdf / .json")


if __name__ == "__main__":
    main()
