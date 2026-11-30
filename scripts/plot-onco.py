#!/usr/bin/env python3
"""onco-pipeline: QoS over time of two runs with the same seed (A baseline, B policy).

  A, B  run ids with onco-series.csv (scripts/onco-collect.py)
  -> results/onco-compare-<A>-vs-<B>.png / .pdf
Runs inside tools/plot (pinned matplotlib).
"""
import csv
import json
import os
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import MultipleLocator  # noqa: E402

TEXT, TEXT_2, GRID = "#191919", "#666666", "#e6e6e6"
COLOR_A, COLOR_B = "#8c8c8c", "#257de0"
NODE_COLOR = {"fog-1": "#6a4ce2", "cloud-1": "#008a17", "fog-2": "#ee7fac"}


def load(run):
    path = os.path.join("results", run, "onco-series.csv")
    if not os.path.exists(path):
        sys.exit(f"ABORTED: {path} missing (run scripts/onco-collect.py)")
    rows = list(csv.DictReader(open(path)))
    summary = json.load(open(os.path.join("results", run, "onco-summary.json")))
    return rows, summary


def col(rows, name):
    return [(float(r["t_s"]), float(r[name])) for r in rows if r.get(name) not in ("", None)]


def main():
    a, b = os.environ.get("A"), os.environ.get("B")
    if not (a and b):
        sys.exit("ABORTED: set A and B")
    (ra, sa), (rb, sb) = load(a), load(b)
    plt.rcParams.update({"font.size": 8.5, "axes.edgecolor": TEXT_2, "axes.labelcolor": TEXT,
                         "xtick.color": TEXT_2, "ytick.color": TEXT_2, "axes.linewidth": 0.6})
    fig, axes = plt.subplots(4, 1, figsize=(7, 7.4), sharex=True,
                             gridspec_kw={"height_ratios": [0.9, 1.4, 1.2, 0.45], "hspace": 0.2})
    ax_load, ax_qos, ax_lat, ax_place = axes

    def style(ax, label):
        ax.set_ylabel(label)
        ax.grid(axis="y", color=GRID, linewidth=0.6)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)

    x, y = zip(*col(ra, "arrivals_per_min"))
    ax_load.plot(x, y, color=TEXT_2, lw=1.5)
    ax_load.set_ylim(bottom=0)
    style(ax_load, "studies/min\n(arrivals)")

    for rows, color, name, s in ((ra, COLOR_A, "A", sa), (rb, COLOR_B, "B", sb)):
        pts = col(rows, "qos")
        if pts:
            x, y = zip(*pts)
            ax_qos.plot(x, y, color=color, lw=1.8,
                        label=f"{name}: mean {s['qos_mean']:.2f}, below 0.8 for {s['qos_below_0_8_s']} s")
        pts = col(rows, "e2e_p95_s")
        if pts:
            x, y = zip(*pts)
            ax_lat.plot(x, y, color=color, lw=1.8, label=f"{name}: p95 {s['e2e_p95_s']:.0f} s overall")
    ax_qos.axhline(0.8, color=TEXT_2, lw=1, ls=(0, (1, 2)))
    ax_qos.annotate("policy threshold 0.8", (1, 0.8), xycoords=("axes fraction", "data"),
                    xytext=(-2, 3), textcoords="offset points", ha="right", fontsize=8, color=TEXT_2)
    ax_qos.set_ylim(0, 1.05)
    ax_qos.legend(loc="lower left", frameon=False, fontsize=8)
    style(ax_qos, "app QoS (0-1)")
    ax_lat.axhline(30, color=TEXT_2, lw=1, ls=(0, (1, 2)))
    ax_lat.annotate("SLO 30 s", (1, 30), xycoords=("axes fraction", "data"), xytext=(-2, 3),
                    textcoords="offset points", ha="right", fontsize=8, color=TEXT_2)
    ax_lat.set_ylim(bottom=0)
    ax_lat.legend(loc="upper left", frameon=False, fontsize=8)
    style(ax_lat, "study-to-alert\np95 (s)")

    # placement of analysis in B
    pts = [(float(r["t_s"]), r["analysis_node"]) for r in rb if r.get("analysis_node")]
    spans = []
    for t, n in pts:
        if spans and spans[-1][2] == n and t - spans[-1][1] <= 6:
            spans[-1][1] = t
        else:
            spans.append([t, t, n])
    for t_a, t_b, n in spans:
        ax_place.barh(0, t_b - t_a + 5, left=t_a, height=0.6, color=NODE_COLOR.get(n, TEXT_2))
    for n, c in NODE_COLOR.items():
        if any(s[2] == n for s in spans):
            ax_place.barh(0, 0, color=c, label=n)
    ax_place.set_yticks([])
    ax_place.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncol=3, frameon=False, fontsize=8)
    style(ax_place, "B: analysis\non")
    ax_place.set_xlabel("s from load start")
    ax_place.xaxis.set_major_locator(MultipleLocator(60))
    ax_place.set_xlim(-30, max(float(r["t_s"]) for r in ra))

    fig.text(0.125, 0.965, f"A = {a}", color=COLOR_A, fontsize=8)
    fig.text(0.125, 0.947, f"B = {b}  ({len(sb['migrations'])} migrations of analysis)",
             color=COLOR_B, fontsize=8)
    out = os.path.join("results", f"onco-compare-{a}-vs-{b}")
    for ext in ("png", "pdf"):
        fig.savefig(f"{out}.{ext}", dpi=200, bbox_inches="tight")
    print(f"--- {out}.png / .pdf")


if __name__ == "__main__":
    main()
