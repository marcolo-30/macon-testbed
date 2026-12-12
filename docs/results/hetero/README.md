# hetero: heterogeneous nodes and links (v0.8)

Scenario [`scenarios/hetero.yaml`](../../../scenarios/hetero.yaml), seed 1: the 7-node
hierarchy of `current-7`, but fog-1 is a bigger gateway (`gateway-xl`, 3 cores, 3 GB),
edge-2 a faster board (`rpi5`, 2 cores, 1.5 GB), cloud-1 has 3 GB, edge ↔ own fog links
are 6 ms and edge ↔ cloud is a slow WAN (80 ms, 10 Mbit/s). One app (`app1`, µBench
chain-3) on edge-1, load `onoff-long`, QoS simple (SLO 300 ms).

**The testbed builds what the scenario says.** Applying it changed the node limits and the
netem rules without recreating the cluster (under a minute). `macon verify
scenarios/hetero.yaml`: 35 passed, 0 failed; CPU and memory limits equal to the scenario's
on every node; all 42 links within tolerance of the new design (e.g. edge ↔ own fog 7.5 ms
vs 6, edge-2 → cloud-1 76 ms vs 80).

**The agent uses the real capacity.** The agents receive the scenario's `{profile: cores}`
table (`CNP_CAPACITY_CORES`). When logic saturated edge-1, the agent scored edge-2 0.882,
fog-1 0.860, staying 0.606 and moved logic to edge-2 (2 cores, cheaper edge tier), where it
stayed, using about 45 % of the node per burst. Before v0.8 edge-2 was a 1-core rpi to the
agent.

| Run | Mean QoS | Time QoS < 0.8 | Worst p95 | Migrations | Cost |
|---|---|---|---|---|---|
| No agent | 0.389 | 490 s | 9.8 s | 0 | 549 |
| **Reactive** | **0.934** | **50 s** | 3.7 s | 1 (logic: edge-1 → edge-2) | 557 |

![Load and QoS](hetero_qos.png)
![Node CPU, % of own capacity](hetero_cpu.png)

One seed: it validates the mechanism, not a statistical result. Files:
`hetero_timeseries.json` (from Prometheus), `make_hetero.py` (figures; `--refresh`
re-reads Prometheus, needs the runs in `results/`), `summary.md` (`macon report`), PDFs.
