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

Files: `summary.md` (medians and paired Wilcoxon, from `macon report`), `runs.csv` / `runs.json`
(one row per run), `timeseries.json` (QoS of the four arms and offered load, seed 11, 5 s step,
from Prometheus), `figures/` (PDF and PNG). Redraw: `python scripts/paper_figures.py`.

Known anomaly: in `reactive` seed 12 the app froze for about 5.5 min right after a migration
to fog-1 (QoS flat at 0.10, one request hung 339 s with a 30 s timeout; the load phase lasted
16 min instead of about 11). Not explained yet; without that seed, proactive still beats
reactive in 9/9 seeds (p = 0.004).
