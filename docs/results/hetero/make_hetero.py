"""Figures of the v0.8 hetero test (heterogeneous nodes and links, one app, seed 1).

Runs: hetero-none-s1, hetero-reactive-s1 (results/<run>/manifest.json, agent events).
Series from Prometheus (PROMETHEUS_URL), cached in hetero_timeseries.json.
Outputs: hetero_qos.png/pdf (load, QoS, migration), hetero_cpu.png/pdf (node CPU, % of its own capacity).
Usage: python make_hetero.py [--refresh]
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))   # docs/results/hetero -> repo
PROM = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
CACHE = os.path.join(HERE, "hetero_timeseries.json")
RUNS = [("none", "hetero-none-s1"), ("reactive", "hetero-reactive-s1")]
LABEL = {"none": "No agent", "reactive": "Reactive"}
COLOR = {"none": "#8a8a8a", "reactive": "#f47230"}
CAP = {"edge-1": 1, "edge-2": 2, "fog-1": 3}          # hetero.yaml: rpi, rpi5, gateway-xl
NODE_LABEL = {"edge-1": "edge-1 (1 core, home)", "edge-2": "edge-2 (rpi5, 2 cores)", "fog-1": "fog-1 (gateway-xl, 3 cores)"}
NODE_STYLE = {"edge-1": "-", "edge-2": (0, (4, 2)), "fog-1": (0, (1, 1.5))}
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
        series = lambda r: [[float(x) - t0, float(v)] for x, v in (r[0]["values"] if r else [])]
        d = {"qos": series(qrange('avg(app_qos{app="app1"})', t0, t1)),
             "load": series(qrange('sum(rate(app_arrivals_total{app="app1"}[30s]))', t0, t1)), "cpu": {}, "moves": []}
        for node in CAP:
            d["cpu"][node] = series(qrange(f'max(k8s_node_cpu_utilization_ratio{{continuum_node="{node}"}})', t0, t1))
        ev = os.path.join(REPO, "results", run, "agent-d1", "events.jsonl")
        if os.path.exists(ev):
            for line in open(ev):
                e = json.loads(line)
                if e["kind"] == "migration_done":
                    ts = datetime.fromisoformat(e["t"]).timestamp() - t0
                    d["moves"].append([ts, e.get("component"), e.get("origin"), e.get("target")])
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

    fig, (top, bot) = plt.subplots(2, 1, figsize=(7.0, 3.9), sharex=True, gridspec_kw={"height_ratios": [1, 1.6]})
    load = data["none"]["load"]
    top.plot([p[0] for p in load], [p[1] for p in load], color=INK2, lw=1.1)
    top.fill_between([p[0] for p in load], [p[1] for p in load], color=INK2, alpha=0.12, linewidth=0)
    top.set_ylabel("arrivals (req/s)")
    top.set_title("Offered load (onoff-long, seed 1: the same in both runs)", loc="left")
    for key, _ in RUNS:
        pts = data[key]["qos"]
        bot.plot([p[0] for p in pts], [p[1] for p in pts], color=COLOR[key], lw=1.5 if key == "reactive" else 1.1,
                 label=LABEL[key], zorder=3 if key == "reactive" else 2)
    for ts, comp, a, b in data["reactive"]["moves"]:
        bot.axvline(ts, color=COLOR["reactive"], lw=0.8, ls=(0, (2, 2)))
        bot.annotate(f"{comp}: {a} → {b}", (ts, 0.06), xytext=(4, 0), textcoords="offset points", fontsize=7, color=INK)
    bot.axhline(0.8, color=INK, lw=0.7, ls=(0, (4, 3)))
    bot.set_ylim(-0.03, 1.05)
    bot.set_ylabel("QoS")
    bot.set_xlabel("time since the load started (s)")
    bot.legend(loc="lower right", frameon=False, ncol=2)
    save(fig, "hetero_qos")

    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.6), sharey=True)
    for ax, (key, _) in zip(axes, RUNS):
        for node, cap in CAP.items():
            pts = data[key]["cpu"][node]
            ax.plot([p[0] for p in pts], [100 * p[1] / cap for p in pts], color=INK if node != "edge-1" else INK2,
                    ls=NODE_STYLE[node], lw=1.2, label=NODE_LABEL[node])
        ax.set_title(LABEL[key], loc="left")
        ax.set_xlabel("time since the load started (s)")
        ax.set_ylim(0, 110)
    axes[0].set_ylabel("node CPU, % of its own capacity")
    axes[1].legend(loc="upper right", frameon=False)
    save(fig, "hetero_cpu")


if __name__ == "__main__":
    main()
