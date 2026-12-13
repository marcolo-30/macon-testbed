"""Figures of `macon report` results: mean QoS per run (paired by seed) and QoS vs cost.

    pip install matplotlib
    macon suite figures paper-suite.yaml           # every finished step -> results/<suite>-figures/
    python3 -m macon.figures results/<scenario>-report ... --out figures/

For every report directory (its runs.csv) it writes <report>-qos.png (one dot per
run, grey lines join the runs of the same seed, a bar marks each arm's median) and
<report>-qos-cost.png. Seeds with an invalid (stalled) run are left out of every arm,
as in summary.md. Read-only on the results.
"""
import argparse
import csv
import os
import statistics

try:
    import matplotlib
except ImportError:                       # optional: only the figures need it
    raise SystemExit("the figures need matplotlib: pip install matplotlib")
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# One fixed colour per arm (validated categorical palette, slots 1-7): an arm keeps
# its colour in every figure, whichever arms a figure shows.
COLOUR = {"none": "#257de0", "cloud": "#f47230", "reactive": "#00b894", "proactive": "#f2a600",
          "reactive-isolated": "#ee7fac", "reactive-central": "#008a17", "proactive-isolated": "#6a4ce2"}
OTHER = "#9c9c9c"
TEXT, GRID = "#191919", "#e6e6e6"

plt.rcParams.update({"font.size": 8, "axes.edgecolor": "#999999", "axes.labelcolor": TEXT,
                     "xtick.color": TEXT, "ytick.color": TEXT,
                     "axes.spines.top": False, "axes.spines.right": False})


def load(report_dir):
    with open(os.path.join(report_dir, "runs.csv"), newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    bad = {r["seed"] for r in rows if r["valid"] != "True"}
    arms = []
    data = {}
    for r in rows:
        if r["arm"] not in arms:
            arms.append(r["arm"])
        if r["seed"] in bad:
            continue
        data.setdefault(r["arm"], {})[int(r["seed"])] = r
    return arms, data


def qos_figure(name, arms, data, out):
    seeds = sorted(set.intersection(*(set(data[a]) for a in arms if a in data)))
    fig, ax = plt.subplots(figsize=(max(3.0, 1.0 + 0.75 * len(arms)), 2.8))
    for s in seeds:
        ax.plot(range(len(arms)), [float(data[a][s]["qos_mean"]) for a in arms],
                color="#d0d0d0", lw=0.7, zorder=1)
    for i, arm in enumerate(arms):
        ys = [float(data[arm][s]["qos_mean"]) for s in seeds]
        ax.scatter([i] * len(ys), ys, s=20, color=COLOUR.get(arm, OTHER), edgecolor="white", lw=0.8, zorder=2)
        med = statistics.median(ys)
        ax.plot([i - 0.22, i + 0.22], [med, med], color=TEXT, lw=1.4, zorder=3)
        ax.text(i + 0.26, med, f"{med:.3f}", va="center", ha="left", fontsize=7, color=TEXT)
    tilt = len(arms) > 4 or any(len(a) > 9 for a in arms)        # long names would overlap
    ax.set_xticks(range(len(arms)), arms, rotation=20 if tilt else 0, ha="right" if tilt else "center")
    ax.set_xlim(-0.5, len(arms) - 0.3)
    ax.set_ylabel("Mean application QoS per run")
    ax.set_title(f"{name}: n = {len(seeds)} paired seeds (bar = median)", fontsize=8, color=TEXT, loc="left")
    ax.grid(axis="y", color=GRID, lw=0.6)
    ax.set_axisbelow(True)
    fig.tight_layout()
    path = os.path.join(out, f"{name}-qos.png")
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def cost_figure(name, arms, data, out):
    seeds = sorted(set.intersection(*(set(data[a]) for a in arms if a in data)))
    fig, ax = plt.subplots(figsize=(3.6, 2.8))
    for arm in arms:
        xs = [float(data[arm][s]["cost_units"]) for s in seeds]
        ys = [float(data[arm][s]["qos_mean"]) for s in seeds]
        ax.scatter(xs, ys, s=18, color=COLOUR.get(arm, OTHER), edgecolor="white", lw=0.6, label=arm, zorder=2)
    ax.set_xlabel("Resource cost (core-seconds x tier price)")
    ax.set_ylabel("Mean application QoS per run")
    ax.set_xlim(left=0)
    ax.grid(color=GRID, lw=0.6)
    ax.set_axisbelow(True)
    ax.legend(frameon=False, fontsize=7, handletextpad=0.3, loc="best")
    fig.tight_layout()
    path = os.path.join(out, f"{name}-qos-cost.png")
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("reports", nargs="+", help="report directories (results/<scenario>-report)")
    ap.add_argument("--out", default="figures", help="output directory (default: figures/)")
    ap.add_argument("--name", action="append", default=[],
                    help="figure name per report, in order (default: the scenario name)")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    for i, rep in enumerate(a.reports):
        name = a.name[i] if i < len(a.name) else os.path.basename(rep.rstrip("/")).removesuffix("-report")
        arms, data = load(rep)
        print(qos_figure(name, arms, data, a.out))
        print(cost_figure(name, arms, data, a.out))


if __name__ == "__main__":
    main()
