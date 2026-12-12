# onco-pipeline: design (v0.5.0, draft)

> Design document of v0.5.0, kept as written. Since v0.7.0 the general application
> of the experiments is `apps/ubench`; the onco scenario plug-in and models live on
> the branch `onco`, and `main` keeps the v0.5/v0.6 compose setup (README, section 4).

A synthetic oncology imaging pipeline for the MACON testbed: chest CT studies
flow from scanners (edge) through a hospital server (fog) to a regional cloud,
over MQTT. It replaces the single-endpoint `qos-app` as the application under
test, with several components, heavy data, state, and a clinical SLO.

The application model follows µBench (Detti et al., IEEE TPDS 2023): one
container image whose behaviour (role, CPU cost, message sizes) is set by
configuration, so the same code builds every component.

**No patient data.** Images are synthetic phantoms (noise volumes with
simulated nodules) generated from a seed.

## Scenario: chest CT triage and follow-up

```
                    cloud-1 = regional cloud (archive, PACS)
                   /
   fog-1 = hospital A server  (MQTT broker, assembler, triage, analysis*)
    /       \
 edge-1    edge-2  = CT scanners (scanner simulator + ingest)

 * analysis can migrate fog-1 <-> cloud-1
```

| Component | Role | Tier (start) | State | Migrable in v0.5 |
|---|---|---|---|---|
| `scanner` | Emits slices of synthetic studies following a seeded arrival schedule | edge | no | no (it is the data source) |
| `ingest` | Anonymises (strips identifiers) and compresses slices | edge | no | no (raw data stays on the device) |
| `assembler` | Collects slices until a study is complete | fog-1 | yes: partial studies | later |
| `analysis` | Nodule segmentation + follow-up: compares with the patient's prior studies | fog-1 | **yes: cache of patient priors** | **yes, fog-1 <-> cloud-1** |
| `triage` | Raises a priority alert for suspicious findings (SLO) | fog-1 | no | no |
| `archive` | Stores studies and findings (PACS stand-in) | cloud-1 | yes: object store | no |

The migrable component is stateful for a clinical reason: oncology follow-up
(tumour response) compares the new study with the patient's earlier ones.
`analysis` keeps those priors in memory. After a migration the cache is either
**restored from a checkpoint** (cost: state transfer) or **rebuilt on demand
from the archive** (cost: slower analyses until it is warm). Both are measured.

## Messaging (MQTT)

Broker: Eclipse Mosquitto, fixed on fog-1 in v0.5. QoS 1 and persistent
sessions: while a consumer is migrating, its messages queue in the broker
instead of being lost; the backlog is a metric.

| Topic | From -> to | Payload |
|---|---|---|
| `onco/slices/raw` | scanner -> ingest | slice header (JSON) + pixels |
| `onco/slices/clean` | ingest -> assembler | anonymised, compressed slice |
| `onco/studies` | assembler -> analysis | complete study (reference + volume) |
| `onco/findings` | analysis -> triage, archive | segmentation summary, change vs prior, urgency |
| `onco/alerts` | triage -> (radiologist) | priority alert |

## State

- `analysis` checkpoints its prior cache to the archive on SIGTERM
  (Kubernetes sends it before deleting the pod) and restores it on start.
  The Deployment uses `strategy: Recreate`, so the old pod saves before the
  new one restores. Checkpoint and restore are reported over MQTT
  (`onco/events/state`) to `triage`, which exports them (the pod that
  measures them is about to disappear).
- Object store: `archive` itself, a minimal HTTP PUT/GET store in the same
  image, on cloud-1. MinIO was the first choice, but its community images
  are no longer published; our own store removes a dependency.
- Why not a Kubernetes volume: k3d `local-path` volumes are bound to one node,
  so a pod using one cannot move.

## Load

Arrival of studies follows the existing seeded profiles
(`scripts/loadgen-schedule.py`), read as studies per minute instead of requests
per second, so every policy sees the same load for a given seed. A fraction of
studies (seeded) are urgent and contain a suspicious nodule.

Sizes (configurable; calibrated on this PC, 2026-11-26):
- slice 128 x 128 x 16 bit = 32 KiB (a clinical CT slice is 512 x 512 = 512 KiB),
  64 slices per study = 2 MiB, scan time 2 s
- `analysis`: 6 s of CPU per study, 4 worker processes: fog-1 (2 cores)
  saturates at about 20 studies/min, cloud-1 (4 cores) copes with the peaks
  (about 27 studies/min) of `onoff-long`
- prior per patient: 256 KiB (downsampled volume), 40 patients
- profile units read as studies per minute (`RATE_SCALE=1`)

## Application QoS: one number over time (the app's "happiness")

The app itself exports `onco_app_qos`, a score in [0, 1] (1 = fully healthy),
every few seconds. The agent decides on this single signal, not on CPU or on
one component's latency. It is a weighted sum of satisfaction terms, each in
[0, 1]:

| Term | Definition | Meaning |
|---|---|---|
| `u_latency` | min(1, SLO / p95 study-to-alert latency) | urgent studies reach the radiologist in time |
| `u_throughput` | min(1, studies completed / studies arrived), over the window | the pipeline keeps up |
| `u_backlog` | 1 / (1 + backlog / backlog_ref) | no work piling up in the broker |
| `u_freshness` | analysis cache hit ratio | follow-up comparisons use the priors (drops after a cold migration) |

QoS = w_lat u_latency + w_thr u_throughput + w_back u_backlog + w_fresh u_freshness,
weights in a config file and recorded in each run's manifest (initial:
0.4 / 0.3 / 0.2 / 0.1). It is computed by the sink (`triage`), which sees every
finding end to end; each term is also exported, so a drop can be explained.

To tell *which* component is hurting the QoS, every message carries a trace of
timestamps: each component stamps when it received and when it published.
`triage` turns that into a per-stage time,
`onco_stage_seconds{component}` = queue wait + processing time per study.

## Agent decision: when, what, where

The agent manages the application (a set of Deployments), not one Deployment.
Each component is declared with its constraints:

```json
{"components": {
  "analysis":  {"deployment": "onco-analysis",  "migrable": true,  "tiers": ["fog", "cloud"]},
  "assembler": {"deployment": "onco-assembler", "migrable": false},
  "ingest":    {"deployment": "onco-ingest",    "migrable": false}}}
```

1. **When (Analyze).** Migrate if `onco_app_qos` stays below a threshold for
   N cycles (threshold policy), or if it is predicted to (predictive policy,
   v0.6.0).
2. **What (Plan, step 1).** Among the migrable components, the one whose
   stage time grew the most against its baseline (its share of the end-to-end
   latency), together with the CPU of the node it runs on. Not migrable
   components are never chosen; if the bottleneck is not migrable, the agent
   logs it and does nothing.
3. **Where (Plan, step 2).** Candidate nodes are those allowed for that
   component (tiers, privacy: only data after `ingest` may leave the
   hospital). Each candidate gets a score from: free CPU against the
   component's demand, RTT to the components it talks to (broker, upstream,
   downstream), tier cost, and the state to move. The best candidate wins;
   none, if no candidate improves on the current node.

Every decision is logged with its inputs (QoS and its terms, stage times,
candidate scores), so each migration can be explained in the paper.

This changes the agent's policy API from `should_migrate()` /
`select_target_node()` to `should_migrate()` / `select_component()` /
`select_target_node(component)`. The `qos-app` policies keep working: a
single-component app.

## Metrics (OTLP, with `continuum_node` like `qos-app`)

- Per component: processing time histogram, messages in/out.
- End to end: **study-to-alert latency** (scan complete -> alert), measured
  with timestamps carried in the messages (all nodes share the host clock).
- Broker backlog per topic (published - consumed).
- State: checkpoint size and time, restore time, cache hit ratio of `analysis`.

SLO (to calibrate): p95 study-to-alert latency of urgent studies.

## Cost J (extension of experiments/cost.json)

Adds a term for state moved (MB) and keeps SLO violation, lost studies,
migrations and resource cost.

## Plan

1. Pinned images and dependencies (Mosquitto 2.1.4 by digest; paho-mqtt, numpy, OpenTelemetry).
2. One image, roles by configuration; run the pipeline locally with docker compose (no cluster).
3. Kubernetes manifests (one Deployment per component, nodeSelector by tier) in `workloads/`.
4. Calibration: saturate fog-1 with `analysis`, check cloud-1 copes.
5. Checkpoint/restore of the prior cache; metrics and Grafana panels.
6. Agent: application with components; policy API when / what / where; QoS-driven threshold policy.
7. Experiments: passive vs threshold on this app, then the predictive policy (v0.6.0).

## Two sites (v0.7, multi-agent)

Two hospitals run as independent copies of the pipeline in the same cluster,
one namespace each, with the same Deployment names inside:

| Site | Namespace | scanner + ingest | broker, assembler, analysis, triage | archive |
|---|---|---|---|---|
| a | `hosp-a` | edge-1 | fog-1 | cloud-1 |
| b | `hosp-b` | edge-3 | fog-2 | cloud-1 |

`SITE=a|b scripts/onco-up.sh` deploys a site; `SITE=a|b scripts/onco-load.sh`
runs its scanner; `SITE=a|b scripts/onco-collect.py` keeps only its series.
The site manifest is generated from `k8s/apps/onco-pipeline.yaml` by
`scripts/onco-site.py` (namespace, nodes, label `site` on every object and pod).
The same script appends `site=<a|b>` to `OTEL_RESOURCE_ATTRIBUTES`, and the
collector turns resource attributes into labels, so every `onco_*` series
carries `site` (e.g. `max(onco_app_qos{site="a"})`). Without `SITE` the scripts
behave as in v0.5 (namespace `apps`, no `site` label).

## Open points

- Bandwidth: links now have a `rate_mbit` limit (netem `rate`, in each
  direction; design assumptions in `infra/variables.tf`): edge-own fog and
  edge-sibling 100, other group 50, fog-fog 100, fog-cloud 50, edge-cloud 20,
  cloud-cloud 1000 Mbit/s. Measured with iperf3 (TCP): fog-1 -> cloud-1 46
  Mbit/s; on the edge links the 0.5 % loss keeps TCP well below the limit
  (edge-1 -> fog-1 29, edge-1 -> cloud-1 11 Mbit/s): nominal limit vs
  effective throughput, as on a real lossy link.
- Later: migrate `assembler` (stateful), the broker itself, and horizontal
  migration between hospitals (fog-1 <-> fog-2), planned for the multi-agent
  version (v0.7.0).
