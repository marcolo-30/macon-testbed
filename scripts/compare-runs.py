#!/usr/bin/env python3
"""Paired comparison of two experiments run with the same seeds.

  A, B   base run names (make experiment RUN=...), e.g. A=c2-passive B=c2-thr-parent
  SEED   seed shown in the time-series panels (default: the seed with the median
         relative change of J, i.e. a representative one, not the best one)

Runs are paired by seed: results/<A>-s<seed>-r<k>/summary.json vs results/<B>-s<seed>-r<k>/.
With REPEAT > 1 the repeats of a seed are averaged first, so the unit is the seed.
Test: exact Wilcoxon signed-rank on the paired differences B - A (no scipy needed:
all 2^n sign assignments are enumerated), plus the sign count.

Output: results/compare-<A>-vs-<B>/compare.png, compare.pdf, compare.json
Runs inside tools/plot (pinned matplotlib): make compare A=c2-passive B=c2-thr-parent
"""
import csv
import datetime as dt
import glob
import itertools
import json
import os
import re
import statistics
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FixedLocator, MultipleLocator, NullLocator  # noqa: E402

TEXT, TEXT_2, GRID = "#191919", "#666666", "#e6e6e6"
COLOR_A, COLOR_B = "#8c8c8c", "#257de0"      # baseline gray, policy under test blue
METRICS = [("J", "cost J", "{:.0f}"),
           ("slo_violation_s", "SLO violation (s)", "{:.0f}"),
           ("lost_requests", "lost requests", "{:.0f}")]


def ts(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def runs_by_seed(base):
    out = {}
    for path in glob.glob(os.path.join("results", f"{base}-s*-r*", "summary.json")):
        m = re.fullmatch(rf"{re.escape(base)}-s(\d+)-r(\d+)", os.path.basename(os.path.dirname(path)))
        if m:
            out.setdefault(int(m.group(1)), []).append(json.load(open(path)))
    return out


def value(summary, key):
    return float(summary["cost"]["J"] if key == "J" else summary["cost"]["terms"][key])


def label(summary):
    pol = summary.get("policy") or {}
    params = pol.get("params") or {}
    extra = ", ".join(f"{k}={v}" for k, v in params.items())
    return f"{pol.get('name', '?')}" + (f" ({extra})" if extra else "")


def wilcoxon_exact(diffs):
    """Exact signed-rank test. Returns W+, one-sided p (B < A), two-sided p."""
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
    p_less = sum(1 for w in dist if w <= w_plus) / total       # B - A tends to be negative
    mean = sum(ranks) / 2
    p_two = min(1.0, sum(1 for w in dist if abs(w - mean) >= abs(w_plus - mean)) / total)
    return w_plus, p_less, p_two


def load_series(run_id):
    run_dir = os.path.join("results", run_id)
    manifest = json.load(open(os.path.join(run_dir, "manifest.json")))
    schedule = json.load(open(os.path.join(run_dir, "load-schedule.json")))
    t0 = ts(manifest["load"]["started_utc"])
    p95, place = [], []
    with open(os.path.join(run_dir, "series.csv"), newline="") as f:
        for r in csv.DictReader(f):
            if r["value"] == "":
                continue
            t = float(r["unix"]) - t0
            if r["metric"] == "app_p95_ms_all":
                p95.append((t, float(r["value"])))
            elif r["metric"] == "app_placement" and float(r["value"]) == 1:
                place.append((t, r["continuum_node"]))
    events = []
    ev_path = os.path.join(run_dir, "events.jsonl")
    if os.path.exists(ev_path):
        events = [json.loads(line) for line in open(ev_path) if line.strip()]
    moves = [(ts(e["t"]) - t0, e.get("target")) for e in events if e["kind"] == "migration_done"]
    offered = [(0.0, schedule["start_rate"])]
    for st in schedule["stages"]:
        offered.append((offered[-1][0] + int(st["duration"][:-1]), st["target"]))
    return sorted(p95), sorted(place), moves, offered


def main():
    a_base, b_base = os.environ.get("A", ""), os.environ.get("B", "")
    if not a_base or not b_base:
        sys.exit("ABORTED: set A and B, e.g. make compare A=c2-passive B=c2-thr-parent")
    a_runs, b_runs = runs_by_seed(a_base), runs_by_seed(b_base)
    seeds = sorted(set(a_runs) & set(b_runs))
    if not seeds:
        sys.exit(f"ABORTED: no common seeds with summary.json for {a_base} and {b_base}")
    for base, runs in ((a_base, a_runs), (b_base, b_runs)):
        profiles = {s["load"]["profile"] for rs in runs.values() for s in rs}
        if len(profiles) != 1:
            sys.exit(f"ABORTED: {base} mixes load profiles {sorted(profiles)}")
    if {s["load"]["profile"] for rs in a_runs.values() for s in rs} != \
       {s["load"]["profile"] for rs in b_runs.values() for s in rs}:
        sys.exit("ABORTED: A and B used different load profiles: not a paired comparison")
    windows = {s.get("rate_window", "30s") for rs in (*a_runs.values(), *b_runs.values()) for s in rs}
    if len(windows) != 1:
        sys.exit(f"ABORTED: different rate windows {sorted(windows)}: not comparable")

    label_a, label_b = label(a_runs[seeds[0]][0]), label(b_runs[seeds[0]][0])
    profile = a_runs[seeds[0]][0]["load"]["profile"]
    per_seed = {key: {s: (statistics.mean(value(x, key) for x in a_runs[s]),
                          statistics.mean(value(x, key) for x in b_runs[s])) for s in seeds}
                for key, _, _ in METRICS}

    stats = {}
    for key, _, _ in METRICS:
        pairs = per_seed[key]
        diffs = [b - a for a, b in pairs.values()]
        rel = [(b - a) / a for a, b in pairs.values() if a]
        w, p_less, p_two = wilcoxon_exact(diffs)
        stats[key] = {
            "A_mean": statistics.mean(a for a, _ in pairs.values()),
            "A_sd": statistics.stdev(a for a, _ in pairs.values()) if len(seeds) > 1 else 0.0,
            "B_mean": statistics.mean(b for _, b in pairs.values()),
            "B_sd": statistics.stdev(b for _, b in pairs.values()) if len(seeds) > 1 else 0.0,
            "diff_mean": statistics.mean(diffs),
            "rel_change_median": statistics.median(rel) if rel else None,
            "B_better_seeds": sum(1 for d in diffs if d < 0),
            "wilcoxon_W_plus": w, "p_one_sided_B_lower": p_less, "p_two_sided": p_two,
        }

    j_rel = {s: (b - a) / a for s, (a, b) in per_seed["J"].items() if a}
    seed = int(os.environ.get("SEED") or sorted(j_rel, key=j_rel.get)[len(j_rel) // 2])
    if seed not in seeds:
        sys.exit(f"ABORTED: SEED={seed} is not a common seed {seeds}")

    out_dir = os.path.join("results", f"compare-{a_base}-vs-{b_base}")
    os.makedirs(out_dir, exist_ok=True)
    report = {
        "A": {"base": a_base, "label": label_a}, "B": {"base": b_base, "label": label_b},
        "profile": profile, "rate_window": windows.pop(), "seeds": seeds,
        "repeats": {s: [len(a_runs[s]), len(b_runs[s])] for s in seeds},
        "per_seed": {k: {s: {"A": a, "B": b} for s, (a, b) in v.items()} for k, v in per_seed.items()},
        "stats": stats, "time_series_seed": seed,
        "test": "exact Wilcoxon signed-rank on per-seed differences B - A",
    }
    json.dump(report, open(os.path.join(out_dir, "compare.json"), "w"), indent=1)

    # ---- figure ---------------------------------------------------------------
    plt.rcParams.update({"font.size": 8.5, "axes.edgecolor": TEXT_2, "axes.labelcolor": TEXT,
                         "xtick.color": TEXT_2, "ytick.color": TEXT_2, "axes.linewidth": 0.6})
    fig = plt.figure(figsize=(7, 7.2))
    gs = fig.add_gridspec(3, 3, height_ratios=[1.25, 0.6, 1.25], hspace=0.42, wspace=0.45)

    def style(ax):
        ax.grid(axis="y", color=GRID, linewidth=0.6)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)

    # Row 1: paired values per seed (one gray line per seed, means in color).
    for col, (key, title, fmt) in enumerate(METRICS):
        ax = fig.add_subplot(gs[0, col])
        for s, (a, b) in per_seed[key].items():
            ax.plot([0, 1], [a, b], color=GRID, lw=1.2, zorder=1)
            ax.scatter([0, 1], [a, b], s=16, c=[COLOR_A, COLOR_B], zorder=2, linewidths=0)
        st = stats[key]
        for x, m, c in ((0, st["A_mean"], COLOR_A), (1, st["B_mean"], COLOR_B)):
            ax.plot([x - 0.18, x + 0.18], [m, m], color=c, lw=2.4, solid_capstyle="round", zorder=3)
        ax.set_xticks([0, 1], ["A", "B"])
        ax.set_xlim(-0.45, 1.45)
        ax.set_ylim(bottom=0)
        ax.set_title(title, fontsize=8.5, color=TEXT, loc="left")
        rel = st["rel_change_median"]
        note = f"{rel:+.0%} median" if rel is not None else ""
        ax.annotate(f"{note}\np={st['p_one_sided_B_lower']:.3f} (1-sided)",
                    (1, 0), xycoords="axes fraction", ha="right", va="bottom",
                    fontsize=7, color=TEXT_2)
        style(ax)
    fig.text(0.125, 0.965, f"A = {a_base}: {label_a}", color=COLOR_A, fontsize=8)
    fig.text(0.125, 0.945, f"B = {b_base}: {label_b}", color=COLOR_B, fontsize=8)
    fig.text(0.98, 0.965, f"profile {profile}, seeds {seeds[0]}-{seeds[-1]} (n={len(seeds)}), paired",
             ha="right", color=TEXT_2, fontsize=8)

    # Rows 2-3: one representative seed over time, both policies.
    a_id = f"{a_base}-s{seed}-r1"
    b_id = f"{b_base}-s{seed}-r1"
    a_p95, _, _, offered = load_series(a_id)
    b_p95, _, b_moves, _ = load_series(b_id)
    ax_load = fig.add_subplot(gs[1, :])
    ax_qos = fig.add_subplot(gs[2, :], sharex=ax_load)
    ox, oy = zip(*offered)
    ax_load.plot(ox, oy, color=TEXT_2, lw=1.5)
    ax_load.set_ylabel("offered\nreq/s")
    ax_load.set_ylim(bottom=0)
    ax_load.set_title(f"seed {seed} (median change of J), time from load start", fontsize=8.5,
                      color=TEXT, loc="left")
    plt.setp(ax_load.get_xticklabels(), visible=False)
    style(ax_load)

    for series, color, name in ((a_p95, COLOR_A, "A"), (b_p95, COLOR_B, "B")):
        if series:
            x, y = zip(*series)
            ax_qos.plot(x, y, color=color, lw=1.8, label=name)
    for t, _ in b_moves:
        for ax in (ax_load, ax_qos):
            ax.axvline(t, color=COLOR_B, lw=0.8, ls=(0, (2, 2)), alpha=0.7)
    slo = a_runs[seed][0].get("slo_p95_ms")
    if slo:
        ax_qos.axhline(slo, color=TEXT_2, lw=1, ls=(0, (1, 2)))
        ax_qos.annotate(f"SLO {slo:.0f} ms", (1, slo), xycoords=("axes fraction", "data"), xytext=(-2, 3),
                        textcoords="offset points", ha="right", fontsize=8, color=TEXT_2)
    ax_qos.set_yscale("log")
    top = max([v for _, v in a_p95 + b_p95] + [10000]) * 1.6
    ticks = [t for t in [30, 100, 300, 1000, 3000, 10000, 30000, 100000] if t <= top]
    ax_qos.yaxis.set_major_locator(FixedLocator(ticks))
    ax_qos.yaxis.set_minor_locator(NullLocator())
    ax_qos.set_yticklabels([f"{t:,}" for t in ticks])
    ax_qos.set_ylim(30, top)
    ax_qos.set_ylabel("p95 latency (ms)")
    ax_qos.set_xlabel("s from load start (dashed: migrations of B)")
    ax_qos.xaxis.set_major_locator(MultipleLocator(60))
    ax_qos.set_xlim(min(ox[0], -30), ox[-1] + 60)
    ax_qos.legend(loc="lower right", bbox_to_anchor=(1, 1.0), frameon=False, fontsize=8, ncol=2)
    style(ax_qos)

    for ext in ("png", "pdf"):
        fig.savefig(os.path.join(out_dir, f"compare.{ext}"), dpi=200, bbox_inches="tight")

    print(f"--- paired comparison, {len(seeds)} seeds {seeds}, profile {profile}")
    print(f"    A = {a_base}: {label_a}")
    print(f"    B = {b_base}: {label_b}")
    for key, title, fmt in METRICS:
        st = stats[key]
        print(f"    {title:<18} A {st['A_mean']:7.1f}±{st['A_sd']:<6.1f} B {st['B_mean']:7.1f}±{st['B_sd']:<6.1f} "
              f"median {st['rel_change_median']:+.0%}  B better {st['B_better_seeds']}/{len(seeds)}  "
              f"p1={st['p_one_sided_B_lower']:.3f} p2={st['p_two_sided']:.3f}")
    print(f"--- {out_dir}/compare.png, compare.pdf, compare.json (time series: seed {seed})")


if __name__ == "__main__":
    main()
