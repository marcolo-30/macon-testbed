# ub-4arms: four ways to manage the same app (v0.7)

Scenario [`scenarios/ub-4arms.yaml`](../../../scenarios/ub-4arms.yaml), run 2026-12-11/12 at commit `7d2de85`
(40 runs, 0 failed). µBench `chain-3` in domain d1 (`logic` starts on edge-1), graded QoS
(SLO 300 ms), load `ramp-burst`, seeds 11-20 (never seen by the proactive model, trained on
`ub-data` seeds 1-10). Arm order rotated per seed.

| Arm | What |
|---|---|
| `none` | no agents; `logic` stays on edge-1 (floor) |
| `cloud` | migrable components on cloud-1, no agents (QoS ceiling, highest cost) |
| `reactive` | agents migrate after QoS < 0.8, return home in the quiet periods |
| `proactive` | agents migrate when the tree predicts P(QoS < 0.8 within 30 s) >= 0.7; same return rule |

Files: `summary.md` (medians and paired Wilcoxon from `macon report`, which drops seed 12: see below;
`--keep-stalled` gives the n = 10 numbers), `runs.csv` / `runs.json`
(one row per run), `timeseries.json` (QoS of the four arms and offered load, seed 11, 5 s step,
from Prometheus), `figures/` (PDF and PNG). Redraw: `python scripts/paper_figures.py`.

Known anomaly: in `reactive` seed 12 the whole testbed stopped for about 5 min: the Windows
host went to sleep ("System Idle", Kernel-Power event 42 at 01:20:06 UTC, resumed 01:25:16;
the laptop had switched to battery at 01:16). Node and probe metrics of every node froze in
that window, one k6 request hung 339 s and the load phase lasted 16 min instead of about 11.
The run is therefore invalid for reasons outside the policy; `figures-excl-s12/` drops seed 12
from every arm (n = 9): proactive still beats reactive in 9/9 seeds (QoS +0.088, 115 s less
below 0.8, p = 0.004), and its extra cost (+8 %) becomes consistent (9/9, p = 0.004).
No other run overlaps a sleep event (Windows System log, 2026-12-11 19:00 - 2026-12-12 05:00).
