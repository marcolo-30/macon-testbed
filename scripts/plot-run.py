#!/usr/bin/env python3
"""QoS over time for one run -> results/<RUN>/qos.png and qos.pdf.

Four panels sharing the time axis (seconds from the load start), one y-scale each:
  1. load: offered (schedule) vs served (app throughput), req/s
  2. QoS: app-level p95 latency (server side, log scale) with the SLO line
  3. placement: node hosting the app (from the agent)
  4. CPU used by the nodes that hosted the app, with their cgroup limits
Vertical lines mark migrations (events.jsonl).

Runs inside tools/plot (pinned matplotlib): make plot RUN=exp001
"""
import csv
import datetime as dt
import json
import os
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FixedLocator, MultipleLocator, NullLocator  # noqa: E402

TEXT, TEXT_2, GRID = "#191919", "#666666", "#e6e6e6"
# Fixed color per logical node (categorical slots of the reference palette, in order):
# the same node keeps its color in every figure.
NODE_ORDER = ["edge-1", "edge-2", "edge-3", "edge-4", "fog-1", "fog-2", "cloud-1"]
SLOTS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#6a4ce2", "#ee7fac", "#008a17"]
NODE_COLOR = dict(zip(NODE_ORDER, SLOTS))


def ts(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def main():
    run_id = os.environ.get("RUN", "")
    run_dir = os.path.join("results", run_id)
    for f in ("manifest.json", "series.csv", "load-schedule.json"):
        if not os.path.exists(os.path.join(run_dir, f)):
            sys.exit(f"ABORTED: results/{run_id}/{f} missing (run experiment-collect first)")
    manifest = json.load(open(os.path.join(run_dir, "manifest.json")))
    schedule = json.load(open(os.path.join(run_dir, "load-schedule.json")))
    cost_path = os.path.join("experiments", "cost.json")
    slo = json.load(open(cost_path))["slo_p95_ms"] if os.path.exists(cost_path) else None
    t0 = ts(manifest["load"]["started_utc"])

    series = {}
    with open(os.path.join(run_dir, "series.csv"), newline="") as f:
        for r in csv.DictReader(f):
            if r["value"] == "":
                continue
            series.setdefault(r["metric"], {}).setdefault(r["continuum_node"], []).append(
                (float(r["unix"]) - t0, float(r["value"])))
    for nodes in series.values():
        for s in nodes.values():
            s.sort()

    events = []
    ev_path = os.path.join(run_dir, "events.jsonl")
    if os.path.exists(ev_path):
        events = [json.loads(line) for line in open(ev_path) if line.strip()]
    migrations = [(ts(e["t"]) - t0, e) for e in events if e["kind"] == "migration_done"]

    # Offered load: k6 ramping-arrival-rate interpolates linearly between stage targets.
    offered = [(0.0, schedule["start_rate"])]
    for st in schedule["stages"]:
        offered.append((offered[-1][0] + int(st["duration"][:-1]), st["target"]))

    # Placement as intervals [(start, end, node)].
    where = sorted((t, node) for node, s in series.get("app_placement", {}).items()
                   for t, v in s if v == 1)
    intervals = []
    for t, node in where:
        if intervals and intervals[-1][2] == node and t - intervals[-1][1] <= 6:
            intervals[-1][1] = t
        else:
            intervals.append([t, t, node])
    hosts = [n for n in NODE_ORDER if any(iv[2] == n for iv in intervals)] or \
            [manifest.get("app", {}).get("start_node")]

    plt.rcParams.update({"font.size": 8.5, "axes.edgecolor": TEXT_2, "axes.labelcolor": TEXT,
                         "xtick.color": TEXT_2, "ytick.color": TEXT_2, "axes.linewidth": 0.6})
    fig, axes = plt.subplots(4, 1, figsize=(7, 7.2), sharex=True,
                             gridspec_kw={"height_ratios": [1.1, 1.4, 0.45, 1.1], "hspace": 0.18})
    ax_load, ax_qos, ax_place, ax_cpu = axes
    window = manifest.get("window", {})
    x_start = ts(window["start_utc"]) - t0 if window else -30
    x_end = ts(window["end_utc"]) - t0 if window else offered[-1][0] + 60

    def style(ax, ylabel):
        ax.set_ylabel(ylabel)
        ax.grid(axis="y", color=GRID, linewidth=0.6)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)

    def end_label(ax, x, y, text, color=TEXT):
        ax.annotate(text, (x, y), xytext=(4, 0), textcoords="offset points",
                    va="center", fontsize=8, color=color, annotation_clip=False)

    # 1. load
    ox, oy = zip(*offered)
    ax_load.plot(ox, oy, color=TEXT_2, lw=1.5, ls=(0, (4, 2)), label="offered (k6 schedule)")
    served = {}
    for s in series.get("app_rps", {}).values():
        for t, v in s:
            served[t] = served.get(t, 0) + v
    if served:
        sx = sorted(served)
        ax_load.plot(sx, [served[t] for t in sx], color=TEXT, lw=2, label=f"served (app, {manifest.get('rate_window', '30s')} rate)")
    style(ax_load, "req/s")
    # above the panel: the migration labels use the top of the plot area
    ax_load.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncol=2, frameon=False, fontsize=8)
    ax_load.set_ylim(bottom=0)

    # 2. QoS (p95, log scale)
    p95 = series.get("app_p95_ms_all", {}).get("", [])
    if p95:
        px, py = zip(*p95)
        ax_qos.plot(px, py, color=TEXT, lw=2)
    ax_qos.set_yscale("log")
    ticks = [30, 100, 300, 1000, 3000, 10000]
    ax_qos.yaxis.set_major_locator(FixedLocator(ticks))
    ax_qos.yaxis.set_minor_locator(NullLocator())
    ax_qos.set_yticklabels([f"{t:,}" for t in ticks])
    top = max([v for _, v in p95] + [10000]) * 1.6
    ticks = [t for t in [30, 100, 300, 1000, 3000, 10000, 30000, 100000] if t <= top]
    ax_qos.yaxis.set_major_locator(FixedLocator(ticks))
    ax_qos.set_yticklabels([f"{t:,}" for t in ticks])
    ax_qos.set_ylim(30, top)
    if slo:
        ax_qos.axhline(slo, color=TEXT_2, lw=1, ls=(0, (1, 2)))
        ax_qos.annotate(f"SLO {slo:.0f} ms", (x_start, slo), xytext=(2, 3), textcoords="offset points",
                        fontsize=8, color=TEXT_2)
    style(ax_qos, "p95 latency (ms)")

    # 3. placement
    for start, end, node in intervals:
        start, end = max(start, x_start), min(end + 5, x_end)
        width = end - start
        if width <= 0:
            continue
        ax_place.broken_barh([(start, width)], (0, 1), facecolors=NODE_COLOR.get(node, TEXT_2),
                             edgecolor="white", linewidth=2)
        if width > 25:
            ax_place.text(start + width / 2, 0.5, node, ha="center", va="center",
                          fontsize=8, color="white", fontweight="bold")
    ax_place.set_yticks([])
    ax_place.set_ylabel("app on", rotation=0, ha="right", va="center")
    for side in ("top", "right", "left"):
        ax_place.spines[side].set_visible(False)

    # 4. CPU of the hosting nodes, with their limits
    nodes_meta = manifest.get("nodes", {})
    limits = {}
    for node in hosts:
        s = series.get("node_cpu_cores", {}).get(node)
        color = NODE_COLOR.get(node, TEXT_2)
        if s:
            cx, cy = zip(*s)
            ax_cpu.plot(cx, cy, color=color, lw=2, label=node)
        limit = nodes_meta.get(node, {}).get("cpu_limit_cores")
        if limit:
            ax_cpu.axhline(limit, color=color, lw=1, ls=(0, (1, 2)))
            limits.setdefault(limit, []).append(node)
    for limit, names in limits.items():   # one label per value (siblings share it)
        ax_cpu.annotate(f"{', '.join(names)} limit {limit:g}", (x_start, limit), xytext=(2, 3),
                        textcoords="offset points", fontsize=8, color=TEXT_2)
    style(ax_cpu, "CPU (cores)")
    ax_cpu.legend(loc="upper right", frameon=False, fontsize=8, ncol=len(hosts))
    ax_cpu.set_ylim(bottom=0)
    ax_cpu.set_xlabel("time from load start (s)")
    ax_cpu.set_xlim(x_start, x_end)
    ax_cpu.xaxis.set_major_locator(MultipleLocator(60))   # one tick per minute

    # Migrations across all panels
    for i, (t, e) in enumerate(migrations):
        for ax in axes:
            ax.axvline(t, color=TEXT_2, lw=1, ls=(0, (3, 2)), zorder=0.5)
        # short label, alternating height so neighbours do not overlap
        ax_load.annotate(f"→ {e.get('target')}", (t, 1.0 if i % 2 == 0 else 0.86),
                         xycoords=("data", "axes fraction"), xytext=(3, -2),
                         textcoords="offset points", va="top", fontsize=8, color=TEXT_2)

    pol = manifest.get("policy", {})
    load = manifest.get("load", {})
    fig.suptitle(f"{run_id}: policy {pol.get('name')}, load {load.get('profile')} (seed {load.get('seed')})",
                 x=0.07, ha="left", fontsize=10, color=TEXT)
    fig.subplots_adjust(left=0.11, right=0.88, top=0.92, bottom=0.07)
    for ext in ("png", "pdf"):
        fig.savefig(os.path.join(run_dir, f"qos.{ext}"), dpi=200)
    print(f"--- results/{run_id}/qos.png and qos.pdf")


if __name__ == "__main__":
    main()
