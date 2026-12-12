"""Paper figures for ub-4arms (none, cloud, reactive, proactive x seeds 11-20).

Inputs, in DIR (default docs/results/ub-4arms): runs.json from `macon report`, and
timeseries.json (QoS and offered load of seed 11, exported from Prometheus).
Outputs: DIR/figures/fig*.pdf and .png (300 dpi).
Usage: python scripts/paper_figures.py [DIR] [--exclude SEED,...]   (drawn with matplotlib 3.11.2)
--exclude drops those seeds from every arm (the comparison stays paired); outputs go to
DIR/figures-excl-s<seeds>/.
"""
import json
import os
import statistics
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
args = sys.argv[1:]
EXCLUDE = []
if "--exclude" in args:
    i = args.index("--exclude")
    EXCLUDE = [int(x) for x in args[i + 1].split(",")]
    del args[i:i + 2]
DATA = os.path.abspath(args[0]) if args else os.path.join(REPO, "docs", "results", "ub-4arms")
HERE = os.path.join(DATA, "figures" + (f"-excl-s{'-'.join(map(str, EXCLUDE))}" if EXCLUDE else ""))
os.makedirs(HERE, exist_ok=True)
RUNS = json.load(open(os.path.join(DATA, "runs.json")))
RUNS = RUNS if isinstance(RUNS, list) else RUNS["runs"]
TS = json.load(open(os.path.join(DATA, "timeseries.json")))

ARMS = ["none", "cloud", "reactive", "proactive"]
LABEL = {"none": "No agent", "cloud": "Cloud (static)", "reactive": "Reactive", "proactive": "Proactive"}
# Fixed colour per arm in every figure (categorical slots 1-3; the baseline is neutral grey).
COLOR = {"proactive": "#257de0", "reactive": "#f47230", "cloud": "#00b894", "none": "#8a8a8a"}
MARKER = {"none": "s", "cloud": "D", "reactive": "^", "proactive": "o"}   # second encoding (print/CVD)
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"
RUNS = [r for r in RUNS if r["seed"] not in EXCLUDE]
SEEDS = sorted({r["seed"] for r in RUNS})
SEED_TXT = (f"{min(SEEDS + EXCLUDE)}-{max(SEEDS + EXCLUDE)} without {', '.join(map(str, EXCLUDE))}"
            if EXCLUDE else f"{SEEDS[0]}-{SEEDS[-1]}")
EXCL_TXT = ""

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8, "axes.titlesize": 8.5, "axes.labelsize": 8,
    "xtick.labelsize": 7.5, "ytick.labelsize": 7.5, "legend.fontsize": 7.5,
    "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2, "ytick.color": INK2,
    "text.color": INK, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "axes.axisbelow": True,
    "pdf.fonttype": 42, "ps.fonttype": 42,
})


def val(arm, seed, key):
    return next(r[key] for r in RUNS if r["arm"] == arm and r["seed"] == seed)


def save(fig, name):
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"{name}.{ext}"), dpi=300, bbox_inches="tight")
    plt.close(fig)
    print("wrote", name)


def paired_strip(ax, key, ylabel, fmt):
    """One column per arm; thin grey lines join the same seed across arms; median as a bar."""
    xs = range(len(ARMS))
    for s in SEEDS:
        ax.plot(xs, [val(a, s, key) for a in ARMS], color="#c8c8c8", lw=0.6, zorder=1)
    for i, a in enumerate(ARMS):
        ys = [val(a, s, key) for s in SEEDS]
        ax.scatter([i] * len(ys), ys, s=22, color=COLOR[a], marker=MARKER[a],
                   edgecolor="white", linewidth=0.6, zorder=3)
        m = statistics.median(ys)
        ax.plot([i - 0.22, i + 0.22], [m, m], color=INK, lw=1.4, zorder=4)
        ax.annotate(fmt(m), (i + 0.26, m), va="center", fontsize=7, color=INK)
    ax.set_xticks(list(xs), [LABEL[a] for a in ARMS])
    ax.set_xlim(-0.4, len(ARMS) - 0.25)
    ax.set_ylabel(ylabel)
    ax.grid(axis="x", visible=False)


# Fig 1: QoS and time below the SLO, per arm and seed (paired).
fig, (a1, a2) = plt.subplots(1, 2, figsize=(7.0, 2.6))
paired_strip(a1, "qos_mean", "Mean QoS (0-1)", lambda m: f"{m:.3f}")
a1.set_ylim(0.5, 1.02)
a1.set_title("(a) Mean QoS per run", loc="left")
paired_strip(a2, "t_qos_lt_0_8", "Time with QoS < 0.8 (s)", lambda m: f"{m:.0f} s")
a2.set_ylim(-15, 470)
a2.set_title("(b) Time below the QoS target", loc="left")
fig.text(0.5, -0.04, f"n = {len(SEEDS)} seeds ({SEED_TXT}){EXCL_TXT}, same load per seed in every arm; "
         "grey lines join runs of the same seed; black bar = median.", ha="center", fontsize=7, color=INK2)
fig.tight_layout()
save(fig, "fig1_qos_paired")

# Fig 2: QoS-cost trade-off (each run a point; median of each arm larger).
fig, ax = plt.subplots(figsize=(3.5, 2.8))
for a in ARMS:
    xs = [val(a, s, "cost_units") for s in SEEDS]
    ys = [val(a, s, "qos_mean") for s in SEEDS]
    ax.scatter(xs, ys, s=14, color=COLOR[a], marker=MARKER[a], alpha=0.55, edgecolor="none")
    mx, my = statistics.median(xs), statistics.median(ys)
    ax.scatter([mx], [my], s=60, color=COLOR[a], marker=MARKER[a], edgecolor="white", linewidth=1.2,
               zorder=4, label=LABEL[a])
    dx, dy, ha = {"none": (0, -0.035, "center"), "cloud": (0, -0.04, "center"),
                  "reactive": (-30, -0.035, "right"), "proactive": (-40, 0.02, "right")}[a]
    ax.annotate(LABEL[a], (mx + dx, my + dy), ha=ha, fontsize=7, color=INK)
ax.set_xlabel("Cost (core-seconds weighted by tier price)")
ax.set_ylabel("Mean QoS (0-1)")
ax.set_ylim(0.5, 1.03)
ax.legend(loc="lower right", frameon=False, handletextpad=0.3, borderaxespad=0.2)
ax.set_title(f"QoS vs cost (median of {len(SEEDS)} seeds, large marker)", loc="left")
fig.tight_layout()
save(fig, "fig2_qos_cost")

# Fig 3: one seed over time: offered load and QoS of every arm, with the migrations.
seed = 11
load = TS[f"load-s{seed}"]
fig, (top, bot) = plt.subplots(2, 1, figsize=(7.0, 3.6), sharex=True,
                               gridspec_kw={"height_ratios": [1, 2.2], "hspace": 0.12})
top.plot(load["t"], load["rps"], color=INK2, lw=1.2)
top.fill_between(load["t"], load["rps"], color=INK2, alpha=0.12, linewidth=0)
top.set_ylabel("Load (req/s)")
top.set_title(f"Seed {seed}: offered load (top) and application QoS (bottom)", loc="left")
for a in ARMS:
    d = TS[f"{a}-s{seed}"]
    bot.plot(d["t"], d["qos"], color=COLOR[a], lw=1.3, label=LABEL[a], zorder=3 if a == "proactive" else 2)
bot.axhline(0.8, color=INK, lw=0.8, ls=(0, (4, 3)))
bot.annotate("QoS target 0.8", (5, 0.81), ha="left", va="bottom", fontsize=7, color=INK)
for a, y in (("reactive", -0.09), ("proactive", -0.15)):
    for t, src, dst in TS[f"{a}-s{seed}"]["migrations"]:
        bot.plot([t], [y], marker="v" if dst.startswith("fog") else "^", ms=4.5, color=COLOR[a],
                 clip_on=False, zorder=4)
bot.set_ylim(-0.2, 1.05)
bot.set_yticks([0, 0.2, 0.4, 0.6, 0.8, 1.0])
bot.set_ylabel("QoS (0-1)")
bot.set_xlabel("Time since load start (s)")
h, l = bot.get_legend_handles_labels()
fig.legend(h, l, loc="upper right", ncol=4, frameon=False, bbox_to_anchor=(0.99, 0.985))
fig.text(0.5, -0.03, "Markers below the axis: migrations of the reactive (upper row) and proactive (lower row) agents; down = to fog, up = back home to the edge.",
         ha="center", fontsize=7, color=INK2)
save(fig, "fig3_timeline_s11")

# Fig 4: per-seed paired difference, proactive - reactive.
fig, (a1, a2) = plt.subplots(1, 2, figsize=(7.0, 2.3))
for ax, key, lab, good_up in ((a1, "qos_mean", "Delta mean QoS (proactive - reactive)", True),
                              (a2, "t_qos_lt_0_8", "Delta time QoS < 0.8 (s)", False)):
    d = [val("proactive", s, key) - val("reactive", s, key) for s in SEEDS]
    ax.bar([str(s) for s in SEEDS], d, color=COLOR["proactive"], width=0.6, edgecolor="white", linewidth=0.8)
    ax.axhline(0, color=INK2, lw=0.8)
    ax.set_xlabel("Seed")
    ax.set_ylabel(lab)
    ax.grid(axis="x", visible=False)
    better = sum(1 for x in d if (x > 0) == good_up and x != 0)
    ax.set_title(f"Proactive better in {better}/{len(d)} seeds (median {statistics.median(d):+.3g}{'' if good_up else ' s'})", loc="left")
fig.tight_layout()
save(fig, "fig4_paired_diff")
