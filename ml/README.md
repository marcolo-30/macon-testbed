# Proactive policy (v0.8 groundwork): predicting a QoS breach

Goal: the agent migrates **before** the application QoS breaks, using a simple,
explainable predictor, and we can compare no agent vs reactive vs proactive.
Everything here is offline: datasets from saved runs (read-only Prometheus
queries) and models trained in a pinned container. The online runs are proposed
at the end and still have to be run.

## Pieces

| File | Role |
|---|---|
| `agent/predict_features.py` | Features from a history of 5 s samples. Stdlib only. **The same code** builds the dataset and runs in the policies. |
| `agent/predict_tree.py` | Pure-Python evaluator of the exported tree (no scikit-learn in the agent). |
| `agent/policies/proactive_trend.py` | No ML: QoS now + slope over the last `window_s` x `ahead_s` < `qos_min` -> act. |
| `agent/policies/proactive_tree.py` | P(breach within the model horizon) from the tree >= `p_min` -> act. |
| `agent/metrics-onco-proactive.conf` | `metrics-onco.conf` plus `offered_cores`, `own_cpu_cores` (as in v0.6) and `arrivals_per_min`, `offered_now_cores` (features). |
| `ml/build_dataset.py` | Saved runs -> one row per 5 s per run, CSV + JSON (feature list, sources). |
| `ml/train_tree.py`, `ml/train.sh` | Tree + baselines, leave-one-run-out CV, exports the tree JSON and a report. |
| `ml/requirements.txt` | Exact pins for training only (scikit-learn 1.9.1, numpy 2.5.5, ...; `pip freeze` in `python:3.12-slim@sha256:5e2b...`). |
| `ml/models/onco-tree-h30.json` | **Recommended model** (H = 30 s, depth 3, 8 leaves, 2.3 KB) and its `-report.json`. |
| `ml/models/onco-tree-h60.json` | Same with H = 60 s (kept for the comparison below; not recommended). |
| `agent/tests/test_predict.py` | Unit tests: features, tree evaluator, both policies with a stub agent. |

Only the WHEN changes. `qos_threshold.py` now has a `trigger()` hook (reactive
rule, same messages as before); the proactive policies subclass `qos_cnp`
(which subclasses `qos_threshold`), so what (the slowest migrable component),
where (fit, RTT and tier cost; Contract Net when peers are configured) and the
return home are unchanged. Without Contract Net peers, `qos_cnp` behaves like
`qos_threshold` except that it uses `offered_cores` and `own_cpu_cores` for the
demand, which matters for a proactive move (before saturation, "CPU of the node
x stage growth" underestimates the coming demand, so staying would always win).
Both proactive policies keep the reactive rule as a fallback
(`reactive_fallback`), and after acting they disarm until the predictor clears
(trend above `qos_min + rearm_margin`, or P < `rearm_p`): one trend, one action.

```bash
make ml-dataset ML_H=30          # results/ml/onco-h30.csv + .json (inputs cached in results/ml/inputs/)
make ml-train ML_H=30            # ml/models/onco-tree-h30.json + -report.json, table on stdout
make ml-test                     # unit tests in the agent image (stdlib parts also run with plain python3)
```

policy.conf examples (paths relative to the agent config dir or its parent):

```json
{"policy": "proactive_trend", "params": {"window_s": 30, "ahead_s": 60}}
{"policy": "proactive_tree", "params": {"model": "ml/models/onco-tree-h30.json", "p_min": 0.5}}
```

## Data

- **Runs:** the 20 runs of `results/onco-n10` (v0.5.0, onco pipeline, profile
  `onoff-long`, seeds 1-10): 10 without agent (`passive`) and 10 with the
  reactive `qos_threshold`. Each run is replayed with the exact PromQL of
  `agent/metrics-onco-proactive.conf`, evaluated every 5 s with `query_range`
  over the run window (Prometheus keeps the history; the replayed inputs are
  cached per run in `results/ml/inputs/`, so `--offline` rebuilds without
  Prometheus). The placement of `analysis` comes from `macon_app_placement`.
- **Reactive runs, masked:** a migration changes the future, so a row is
  dropped when a migration was planned in (t, t + H] before any breach in that
  interval. Passive runs are used as they are.
- **Label:** y = 1 if QoS < 0.8 at any sample in (t, t + H]. The tree learns
  only from rows where QoS is still >= 0.8 (predicting the breach is the
  proactive task; once QoS is below, the reactive rule takes over).
- **Size (H = 30 s):** 2373 rows, 1681 with QoS >= 0.8, of which 474 positive
  (28 %); 121 breach onsets, 69 of them after >= 30 s of good QoS (the events
  used for lead time). H = 60 s: 2170 rows, 1493 with QoS ok, 763 positive (51 %).
  Datasets (~0.4 MB each) live in `results/ml/` (not committed).

### Features (all computed at the newest sample by `predict_features.compute`)

| Feature | Meaning |
|---|---|
| `qos` | application QoS now (0..1) |
| `qos_slope_30`, `qos_slope_60` | least-squares slope of QoS over the last 30 / 60 s (per minute) |
| `qos_min_60` | lowest QoS of the last 60 s |
| `arrivals_per_min`, `arrivals_slope_30` | arrivals per minute (30 s rate) and its 30 s slope (per minute) |
| `offered_now_cores` | arrival rate x CPU seconds per study (1 min rate x 5 min mean) |
| `load_ratio` | `offered_now_cores` / CPU capacity of the component's node |
| `offered_slope_60` | slope of `offered_now_cores` over 60 s |
| `cpu_util`, `cpu_slope_30` | CPU of the component's node / capacity, and its 30 s slope |
| `cpu_sat_s` | seconds the node CPU has been >= 95 % of capacity without a break |
| `stage_s`, `stage_slope_30` | mean stage time of the migrable component (30 s rate) and its slope |
| `since_load_change_s` | seconds since the arrival rate last changed sharply (> 12/min and > 50 % vs 15 s before) |

Node features use only the samples taken on the node where the component is
now, so a migration needs no history reset. Missing inputs are carried
forward. **Offline = online:** replaying two cached runs through
`proactive_tree` (stub agent, fake clock) gives exactly the dataset's
probabilities (max |difference| = 0.0 on 118 and 120 rows).

## Results (leave-one-run-out CV, 20 folds)

Reactive = `QoS < 0.8 for 3 cycles` (today's `qos_threshold`). Trend = QoS now +
slope over W s x A s < 0.8. Tree = depth 3, min 20 rows per leaf, P >= p.
`c` = consecutive cycles required. Row metrics are on rows with QoS >= 0.8
(the reactive rule never fires there by definition). Event metrics are per
breach onset: *caught early* = an alarm in [onset - H, onset) after the
previous breach; *lead* = onset - first alarm (negative = after the breach
started); *+ reactive* = proactive alarm OR reactive rule (how the policies
run), caught within [onset - H, onset + 60 s]; *false alarms* = alarm episodes
with no breach in the next H, per hour of good QoS.

**H = 30 s (recommended)**; always-alarm precision (base rate) = 0.28; 69 onsets.

| Predictor | Precision | Recall | F1 | Caught early | Median lead (s) [p25, p75] | + reactive: caught | False alarms /h |
|---|---|---|---|---|---|---|---|
| reactive (3 cycles) | - | 0 | - | 0 % | -10 [-14, -10] | 67 % | 2.1 |
| trend W30 A30 | 0.59 | 0.27 | 0.37 | 64 % | 10 [-5, 10] | 97 % | 21.8 |
| **trend W30 A60** (policy default) | 0.54 | 0.35 | 0.42 | 78 % | 10 [5, 15] | 100 % | 28.7 |
| trend W60 A60 | 0.49 | 0.28 | 0.35 | 55 % | 5 [-10, 10] | 96 % | 18.4 |
| trend W30 A60, confirm 2 | 0.51 | 0.15 | 0.24 | 54 % | 5 [5, 10] | 91 % | 13.3 |
| **tree d3, p 0.5** (policy default) | 0.56 | 0.53 | **0.55** | **81 %** | **15 [10, 30]** | 99 % | 31.7 |
| tree d3, p 0.5, confirm 2 | 0.57 | 0.35 | 0.43 | 75 % | 10 [5, 25] | 97 % | 21.8 |
| tree d3, p 0.3 | 0.50 | 0.66 | 0.57 | 87 % | 25 [15, 30] | 99 % | 40.3 |
| tree d3, p 0.7 | 0.73 | 0.25 | 0.37 | 58 % | 10 [5, 15] | 80 % | 10.7 |
| tree d2, p 0.5 | 0.57 | 0.50 | 0.53 | 81 % | 15 [10, 20] | 99 % | 23.6 |
| tree d4, p 0.5 | 0.63 | 0.47 | 0.54 | 81 % | 15 [10, 25] | 99 % | 25.7 |

Trained on the 10 passive runs only (H = 30 s, 776 rows with QoS ok, 36 onsets):
tree d3 p 0.5 F1 0.63, caught early 92 %, median lead 22.5 s, 33 false alarms/h;
trend W30 A60 F1 0.43, 78 %, 10 s, 23/h. Same picture without the masked reactive runs.

**H = 60 s** (base rate 0.51; 69 onsets): tree d3 p 0.5 F1 0.71, caught early
99 %, median lead 50 s, but 35.7 false alarms/h and row precision 0.62, barely
above the base rate: its biggest leaf (890 rows, P = 0.61) fires on almost
every healthy row. With bursts every ~2 min, "a breach within 60 s" is true
half the time, and the tree learns the period of the `onoff-long` profile
(e.g. "the node is idle and QoS is perfect -> P = 0.83") rather than a cause.
Trend W30 A60: F1 0.36, 80 %, 10 s, 20.7/h. Hence H = 30 s for the policy.

### The tree (H = 30 s), in plain words

Importance: arrivals slope 0.53, load ratio 0.27, stage time 0.11, min QoS
0.05, time since the load changed 0.05. Leaves with P >= 0.5 (the policy acts):

1. **P = 0.93 (91 rows):** arrivals are rising fast (> 45.6 per minute, per
   minute) and the offered load is above half the node's CPU.
2. **P = 0.92 (24 rows):** arrivals are flat or falling (slope <= 6.25), the
   offered load exceeds the node's CPU by > 9 % (load ratio > 1.09), and QoS
   was already <= 0.745 in the last minute (it recovered, but the queue is
   not gone).
3. **P = 0.53 (133 rows):** arrivals are rising (slope > 6.25), the offered
   load is still low (<= 0.52 of capacity), and the stage time is normal
   (<= 6.3 s): the start of a burst before the offered-load estimate catches up.
4. **P = 0.52 (289 rows):** arrivals rising moderately (6.25 to 45.6) with
   load above half the node.

Quiet leaves: flat arrivals with load <= 1.09 x capacity (P = 0.09 when the
load changed in the last 87 s, 786 rows; 0.29 otherwise), and a rising load
with an already long stage time (P = 0.14: the burst is already being served).

Reading: in this application a breach is predicted by **a fast rise in
arrivals while the offered load approaches the node's capacity**; the QoS
trend itself reacts later (the trend baseline's 10 s lead vs 15 s).

## Model files: .pkl and .json

`ml/train_tree.py` writes the same tree twice: `ml/models/onco-tree-h30.pkl`
(scikit-learn, joblib; what `proactive_tree` loads by default) and
`ml/models/onco-tree-h30.json` (pure-Python evaluator, no scikit-learn). Training
aborts unless both give the same probability within the JSON rounding (1e-4)
and the same decision at every threshold; `agent/tests/test_predict.py`
(`PickleModel`) checks the same in the agent image (same probability, decision
and decision path over 3000 samples reaching every leaf).

- The agent image installs `agent/requirements-ml.txt`, the exact versions of
  `ml/requirements.txt`: a pickle loads reliably only with the versions that
  wrote it (the agent warns if they differ). Image size 546 MB -> 901 MB.
- Loading a pickle runs code: load only models you trained or trust. The JSON
  file is the safe alternative (`"model": "ml/models/onco-tree-h30.json"`).

## What the policies would have done (offline replay)

`make ml-simulate` (`ml/simulate_policy.py`) replays the WHEN loop of the
policies cycle by cycle on the saved runs: confirmation cycles, re-arming,
reactive fallback (3 cycles below 0.8) and a 25 s block after every action
(COOLDOWN_S 20 + migration). The tree that scores a run was trained on the other
runs only. The replay counts decisions, not outcomes (it cannot know how QoS
would have changed after a move); "useful" = QoS really fell below 0.8 within
H = 30 s of the proactive move. Passive runs (10), 36 breach onsets:

| Policy | Migrations/run | Proactive/run | Useful (%) | False proactive /h | Breaches with a proactive move before (%) | Median lead (s) |
|---|---|---|---|---|---|---|
| reactive (qos_threshold) | 8.6 | 0 | - | 0 | 0 | - |
| trend W30 A60, confirm 1 | 13.0 | 4.9 | 65 | 15.8 | 78 | 10 |
| trend W30 A60, confirm 2 | 11.0 | 2.9 | 72 | 7.4 | 58 | 10 |
| tree p >= 0.5, confirm 1 | 13.3 | 4.7 | 53 | 20.4 | 67 | 15 |
| **tree p >= 0.7, confirm 1** | 11.1 | 3.0 | **77** | **6.5** | **61** | 10 |
| tree p >= 0.7, confirm 3 | 9.1 | 0.7 | 86 | 0.9 | 17 | 5 |

The default threshold of `proactive_tree` is now **p_min = 0.7**: a third of the
false moves of 0.5 for almost the same share of breaches anticipated. With all
20 runs the picture is the same (tree p >= 0.7: 72 % useful, 6.9 false/h, 57 %
of breaches anticipated). Absolute migration counts are high because in a
passive run nothing fixes the saturation, so the reactive rule fires again after
every cooldown; compare policies with each other, not with real runs. The lead
is short (median 10 s): the gain to expect online is a smaller dip, not an
avoided one.

## Limitations

- Few runs (20), one application (onco), one load profile (`onoff-long`,
  bursts of 27 vs 4 studies/min) and one home node (fog-1, 2 cores). The tree
  thresholds (e.g. arrivals slope 45.6/min/min) are specific to this load; the
  features are generic but the model is not.
- Seeds 1-10 drive both training runs; evaluating online with the same seeds
  would replay loads the model has seen. Use new seeds (below).
- The label assumes the future is not changed by the agent; reactive runs are
  masked accordingly, passive runs are clean but spend long periods in breach
  (fewer onsets per run).
- False alarms are frequent (20-30 per hour of good QoS at the chosen
  settings): many bursts do not quite break 0.8. Online, each one may cost a
  migration (2-4 s to Ready, ~48 MiB of state); `min_dwell_s`, the disarm
  hysteresis and `confirm` bound it, but the cost J must be measured.
- Row-level metrics are correlated (5 s rows of the same run); CV is grouped
  by run, but with 20 groups the confidence intervals are wide.
- The trend baseline and the tree settings were chosen on the same data that
  is reported (no separate test set): treat the table as optimistic.
- The QoS term windows (30 s) and the PromQL rates (30 s / 1 min / 5 min)
  smooth the signals, which bounds the achievable lead time.
- `proactive_*` needs `predict_features.py` and `predict_tree.py` in the agent
  image (added to `agent/Dockerfile`; the image must be rebuilt) and the model
  file reachable from the agent (in compose `/config` is `agent/`: mount
  `ml/models` or pass an absolute `model` path).

## Proposed v0.8 experiment (needs online runs; nothing here was run online)

Same scenario as v0.5 (`onco` pipeline, single site, `analysis` home fog-1,
agent with `agent/app-onco.conf` and **`agent/metrics-onco-proactive.conf`**
in every arm, so the agent observes the same thing):

| Arm | policy.conf |
|---|---|
| none | `{"policy": ""}` (passive agent: records placement only) |
| reactive | `{"policy": "qos_cnp", "params": {}}` (same what/where as the proactive arms; no peers = local) |
| proactive_trend | `{"policy": "proactive_trend", "params": {"window_s": 30, "ahead_s": 60}}` |
| proactive_tree | `{"policy": "proactive_tree", "params": {"model": "ml/models/onco-tree-h30.json", "p_min": 0.5}}` |

- **Seeds 11-20** (unseen by the model), profile `onoff-long`; arms run
  back-to-back per seed (paired), order rotated per seed to spread drift.
  4 arms x 10 seeds x ~12 min ~= 8 h. Optional generalization check: 5 seeds of
  `onoff` (shorter bursts) and `mixed` with the same model.
- Per run: `onco-collect.py` (QoS series, summary), `prom-export-runs.py` (raw
  series), events. Report per arm: seconds with QoS < 0.8, QoS mean / min,
  e2e p95, migrations (count, ready_s), proactive vs reactive triggers (from
  the `migration_planned` reason), lead of each proactive action before the
  breach it prevented (or false alarm), and the cost J. Paired Wilcoxon
  (proactive_tree vs reactive, proactive_trend vs reactive) on the seconds
  below 0.8 and on J.
- Expected outcome to test: proactive moves `analysis` at the start of each
  burst (~10-15 s before the breach), so the queue never builds on fog-1;
  the price is more migrations on bursts that would not have breached.
- After the runs: add them (all arms, masked) to the dataset, retrain, and
  check whether the rules hold on unseen seeds.
