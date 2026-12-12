"""Figures of the v0.8 two-apps test: one agent (agent-d1) manages ub1 and hello.

Runs: two-apps-none-s1, two-apps-reactive-s1-before-fix, two-apps-reactive-s1
(results/<run>/manifest.json). Series from Prometheus (PROMETHEUS_URL), cached in
two_apps_timeseries.json. Outputs: two_apps_qos.png/pdf, two_apps_placement.png/pdf.
Usage: python make_two_apps.py [--refresh]
"""
import json
import os
import sys
import urllib.parse
import urllib.request

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))   # docs/results/two-apps -> repo
PROM = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
CACHE = os.path.join(HERE, "two_apps_timeseries.json")
RUNS = [("none", "two-apps-none-s1"), ("before", "two-apps-reactive-s1-before-fix"),
        ("after", "two-apps-reactive-s1")]
LABEL = {"none": "No agent", "before": "Reactive, before the fix", "after": "Reactive, with the fix"}
COLOR = {"none": "#8a8a8a", "before": "#f47230", "after": "#f47230"}
STYLE = {"none": "-", "before": (0, (3, 2)), "after": "-"}
WIDTH = {"none": 1.1, "before": 1.1, "after": 1.6}
APPS = [("ub1", "logic", "ub1 (µBench chain-3), starts on edge-1"), ("hello", "back", "hello (container), starts on edge-2")]
NODES = ["edge-1", "edge-2", "edge-3", "edge-4", "fog-1", "fog-2", "cloud-1"]
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8, "axes.titlesize": 8.5, "axes.labelsize": 8,
    "xtick.labelsize": 7.5, "ytick.labelsize": 7.5, "legend.fontsize": 7.5,
    "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2, "ytick.color": INK2,
    "text.color": INK, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "axes.axisbelow": True,
    "pdf.fonttype": 42, "ps.fonttype": 42,
})


def qrange(expr, start, end, step=5):
    u = f"{PROM}/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": expr, "start": start, "end": end, "step": step})
    return json.load(urllib.request.urlopen(u, timeout=60))["data"]["result"]


def export():
    out = {}
    for key, run in RUNS:
        t = json.load(open(os.path.join(REPO, "results", run, "manifest.json")))["times"]
        t0, t1 = t["load_start"]["epoch"], t["load_end"]["epoch"] + 60
        d = {"duration": t1 - t0}
        for app, comp, _ in APPS:
            r = qrange(f'avg(app_qos{{app="{app}"}})', t0, t1)
            d[app] = [[float(x) - t0, float(v)] for x, v in (r[0]["values"] if r else [])]
            r = qrange(f'max by (continuum_node) (macon_app_placement{{app="{app}", component="{comp}"}}) > 0', t0, t1)
            pts = sorted((float(x) - t0, s["metric"]["continuum_node"]) for s in r for x, _ in s["values"])
            d[f"{app}_node"] = pts
        out[key] = d
    json.dump(out, open(CACHE, "w"))
    return out


def save(fig, name):
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(HERE, f"{name}.{ext}"), dpi=300, bbox_inches="tight")
    plt.close(fig)
    print("wrote", name)


def main():
    data = export() if "--refresh" in sys.argv or not os.path.exists(CACHE) else json.load(open(CACHE))

    fig, axes = plt.subplots(2, 1, figsize=(7.0, 4.2), sharex=True)
    for ax, (app, _, title) in zip(axes, APPS):
        for key, _ in RUNS:
            pts = data[key][app]
            ax.plot([p[0] for p in pts], [p[1] for p in pts], color=COLOR[key], ls=STYLE[key],
                    lw=WIDTH[key], label=LABEL[key], zorder=3 if key == "after" else 2)
        ax.axhline(0.8, color=INK, lw=0.7, ls=(0, (4, 3)))
        ax.set_ylim(-0.03, 1.05)
        ax.set_ylabel("QoS")
        ax.set_title(title, loc="left")
    axes[0].legend(loc="lower left", ncol=3, frameon=False, bbox_to_anchor=(0, 1.12))
    axes[-1].set_xlabel("time since the load started (s)")
    fig.text(0.99, 0.005, "dashed black line: QoS target 0.8", ha="right", fontsize=7, color=INK2)
    save(fig, "two_apps_qos")

    fig, axes = plt.subplots(2, 2, figsize=(7.0, 4.0), sharex=True, sharey=True)
    for col, (app, comp, _) in enumerate(APPS):
        for row, key in enumerate(("before", "after")):
            ax = axes[row][col]
            pts = data[key][f"{app}_node"]
            ax.step([p[0] for p in pts], [NODES.index(p[1]) for p in pts], where="post",
                    color=COLOR[key], ls=STYLE[key], lw=1.4)
            ax.set_yticks(range(len(NODES)), NODES)
            ax.set_title(f"{app} / {comp} · {LABEL[key].lower()}", loc="left")
    for ax in axes[-1]:
        ax.set_xlabel("time since the load started (s)")
    save(fig, "two_apps_placement")


if __name__ == "__main__":
    main()
