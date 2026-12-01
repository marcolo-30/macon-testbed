# Breach predictor for the proactive policies

The proactive policies (`agent/policies/proactive_trend.py`, `proactive_tree.py`)
change only *when* the agent acts: they migrate when a QoS breach (`app_qos` <
`qos_min`) is expected within a horizon H, instead of after it has lasted
`sustain` cycles. What to move and where stay those of `qos_cnp`. This directory
builds the data, trains the tree, and replays the policies offline.

A model belongs to one application (its load and its nodes); this branch holds
the tooling only. Application-specific models, datasets and results live on the
application's branch (`onco` for the oncology pipeline).

## Pieces

| File | What |
|---|---|
| `agent/predict_features.py` | Features at the newest sample (QoS and its slopes, arrivals, offered load, load ratio, node CPU, saturation time, stage time, time since the load changed). Shared by the dataset builder and the policies, so training and online use the same code |
| `agent/predict_tree.py` | `load_model(path)`: `.pkl` (scikit-learn, joblib) or `.json` (pure Python); same probabilities and same decision path |
| `ml/build_dataset.py` | Replays saved runs (v0.5 onco runs or runs of `macon run`) with the agent's own PromQL every 5 s and labels each row: y = 1 if QoS < qos_min within (t, t + H] |
| `ml/train_tree.py` | Decision tree vs the trend baseline vs the reactive rule, leave-one-run-out CV; writes the model as `.pkl` and `.json` and aborts unless both agree |
| `ml/simulate_policy.py` | Replays the policies' decision loop (confirmation, re-arming, reactive fallback, cooldown) on the saved runs, with trees that never saw the run they score |
| `ml/simulate_placement.py` | Adds where the component is (home or away) and what it costs: SLO violation, migrations and resource (tier price x cores x s), J as in `experiments/cost.json`. Calibrates the cost-based return home (`agent/placement_cost.py`): `w_res` x horizon grid |

## Workflow for an application

```bash
# 1. runs without agent (arm none) of the application, several seeds
macon run scenarios/<scenario>.yaml            # arms: [none], seeds: [1, 2, ...]
# 2. dataset (metrics conf = the agent's one for that app, with the predict_features entries)
make ml-dataset ML_NAME=<app>-h30 ML_RUNS='<scenario>-none-s*' ML_METRICS=<metrics conf> ML_COMPONENT=<component>
# 3. tree + baselines (pinned image) -> ml/models/tree-<app>-h30.pkl / .json
make ml-train ML_NAME=<app>-h30
# 4. what the policies would have done, and the cost-based return home
make ml-simulate ML_NAME=<app>-h30
make ml-placement ML_NAME=<app>-h30
```

The agent then runs `proactive_tree` with `{"model": "ml/models/tree-<app>-h30.pkl", "p_min": 0.7}`.

## Going back home: by cost

The proactive policies return a component home only when it is cheaper over the
next `cost_horizon_s`, migration included (`return_mode: cost`,
`agent/placement_cost.py`); P(breach at home) comes from the model evaluated as
if the component ran there. Without it, a proactive move is undone right before
the burst it anticipated (the old rule only sees that QoS is healthy). P(breach) is 0 on a node where the demand (5-min peak of
the offered load) fits in the free CPU: the model was trained where the
component saturated its node and says nothing about bigger nodes. Defaults:
`cost_horizon_s` 30 (the model horizon) and `w_res` 0.05, from
`make ml-placement`; the weights express how much a core-second on each tier is
worth against a second of SLO violation, so they are a choice of the operator.

## Model files: .pkl and .json

- The agent image installs `agent/requirements-ml.txt`, the exact versions of
  `ml/requirements.txt` (training): a pickle loads reliably only with the
  versions that wrote it (the agent warns if they differ). Image 546 MB -> 901 MB.
- Loading a pickle runs code: load only models you trained or trust. The `.json`
  is the safe alternative and needs no scikit-learn.
- `agent/tests/test_predict.py` (`PickleModel`) trains a small tree on synthetic
  data and checks that both files give the same probability, decision and path.

## Requirements

`ml/requirements.txt`: scikit-learn and its dependencies, exact versions from
`pip freeze` in the pinned `python:3.12-slim` image. `ml/train.sh` runs training
and simulation inside that image, so nothing is installed on the host.
