# MACON testbed

Reproducible testbed for MACON experiments, split into two planes:

- **Management plane** (docker compose): ejabberd (XMPP) + OpenTelemetry Collector + Prometheus + Grafana + your SPADE agent.
- **Plane under test**: a local Kubernetes cluster (k3d, created with Terraform) with a hierarchy of edge, fog and cloud nodes. Each node has its own CPU/memory limits and network latency, and runs an OpenTelemetry agent that ships metrics to the collector.

```
┌─ MANAGEMENT PLANE (docker compose) ─────┐        ┌─ PLANE UNDER TEST (k3d + Terraform) ───┐
│ MACON agent (SPADE) ←→ XMPP (ejabberd)  │        │ edge-1 edge-2   edge-3 edge-4          │
│ OTel Collector → Prometheus → Grafana   │ ◄───── │     fog-1           fog-2              │
│ ./results (experiment output)           │  OTLP  │            cloud-1                     │
│                                         │ ─────► │ OTel agent + netprobe on every node    │
└─────────────────────────────────────────┘ kube   └────────────────────────────────────────┘
                                            config
```

## Project status

**Current version:** `v0.7.0` (2026-12-12)

| Tag | Milestone | Status |
|---|---|---|
| `v0.1.0` | Management plane + k3d cluster with edge/fog/cloud workers (Terraform) | Done |
| `v0.2.0` | Per-link network latency, connected planes, node metrics in Grafana, logical node names | Done |
| `v0.3.0` | QoS application, k6 load generator, inter-node latency probe, pinned versions | Done |
| `v0.3.1` | Configurable hierarchical topology (fog groups, edges per fog), one-command `stack-up`/`stack-down`/`status`, `make verify` | Done |
| `v0.4.0` | MACON agent (MAPE-K, hot-swappable policies, migration by nodeSelector), reproducible experiments (`make experiment`, load profiles with seeds, cost J, figures, paired comparison) | Done |
| `v0.5.0` | Oncology imaging pipeline (MQTT microservices with an application QoS), multi-component agent with the `qos_threshold` policy (when / what / where), n=10 paired result, onco Grafana dashboard and offline results viewer | Done |
| `v0.6.0` | Multi-agent coordination over XMPP: one agent per hospital site, FIPA Contract Net between peers, MAS Grafana dashboard with readable message logs | Done |
| `v0.7.0` | Scenarios: infrastructure, agents and applications deployed from one scenario file; common application QoS contract; general application (µBench); agents as pods; proactive policy compared in a 4-arm experiment | Done |
| `v0.8.0` | Bring your own application: generic `container` app type declared in the scenario (image, components, load endpoint), node and link profiles in the scenario, guide and template, `macon validate` checks the QoS contract, several apps per agent | Planned |
| `v0.9.0` | Packaging: `pip install` CLI (`macon doctor/init/up/run/report/down`), `macon-agent` library usable on real clusters, images on a registry pinned by digest | Planned |
| `v1.0.0` | Several applications and topologies (paper release) | Planned |

**Everyday commands**

| Goal | Command |
|---|---|
| Create everything from scratch (management, cluster, apps) | `make stack-up` |
| Check the three layers against the topology | `make verify` |
| Show the state of every layer | `make status` |
| Stop everything, keep the data (volumes) | `make stack-down` |
| Delete everything, volumes included (asks for confirmation) | `make stack-nuke` |
| Run one k6 load from a profile and seed | `make load-run PROFILE=onoff SEED=3` |
| Start / follow / stop the MACON agent | `make agent-up` / `make agent-logs` / `make agent-stop` |
| Run an experiment (policy x profile x seeds) | `make experiment RUN=... POLICY=... PROFILE=... SEEDS="1 2 3"` |
| Compare two experiments run with the same seeds | `make compare A=... B=...` |
| List every target | `make` |
| Preview the nodes and links a topology would create | `make topology` |
| Preview what `cluster-up` would change | `make cluster-plan` |

Each layer also has its own commands, so one layer can be recreated without touching the others:
`make up` / `make down` (management plane), `make cluster-up` / `make cluster-down` (plane under test, `infra/`), `make apps-up` / `make apps-down` (applications, `workloads/`).

**Topology**

The plane under test is a hierarchy: every edge node hangs from a fog node, and the fog nodes hang from the cloud. It is set with three parameters, on the command line or once in `local.mk` (git-ignored):

| Parameter | Meaning | Default |
|---|---|---|
| `FOG` | Number of fog nodes | 1 |
| `EDGE_PER_FOG` | Edge nodes under each fog node (total edge = `FOG` x `EDGE_PER_FOG`) | 1 |
| `CLOUD` | Number of cloud nodes | 1 |
| `RAM_BUDGET_MB` | Safety limit for the sum of the workers' memory ceilings | 9000 |

Example: `make stack-up FOG=2 EDGE_PER_FOG=2 CLOUD=1 RAM_BUDGET_MB=13000` creates 7 workers: `edge-1` and `edge-2` under `fog-1`, `edge-3` and `edge-4` under `fog-2`, and `cloud-1`.
Pass the same values to `make verify`, or keep them in `local.mk`. Changing the number of nodes recreates the cluster (the applications are deployed again).

Design round-trip time between nodes (emulated with `tc netem`, plus jitter and loss; the values are design assumptions, not measurements):

| Link | RTT |
|---|---|
| edge and its own fog | 10 ms |
| two edge nodes under the same fog | 20 ms |
| edge and the fog of another group | 30 ms |
| two edge nodes under different fogs | 40 ms |
| fog and fog | 20 ms |
| fog and cloud | 40 ms |
| edge and cloud | 50 ms |

Node profiles (CPU quota and memory ceiling, enforced with cgroups): edge 1 CPU / 1 GB, fog 2 CPUs / 2 GB, cloud 4 CPUs / 4 GB. The ceilings are limits, not reservations: with 7 workers the whole stack uses about 3.5 GiB at rest.

**What works in v0.4.0**

- Plane under test with configurable edge, fog and cloud nodes: CPU/memory limits, per-link latency, jitter and loss.
- Synthetic QoS application: each request consumes a configurable amount of CPU time, so request latency degrades when the node is saturated.
- k6 load profiles (ramp, on/off, mixed) generated from a seed: the same seed gives the same load for every policy.
- MACON agent (SPADE, MAPE-K loop) that migrates the application between nodes; policies are hot-swappable (`passive`, `threshold`), with a least-privilege ServiceAccount. See [`agent/README.md`](agent/README.md).
- `make experiment`: every run starts from the same state, records a manifest (git SHA, config, versions, node limits), the time series, the agent events, a summary with the cost J, and a figure.
- Inter-node latency probe (TCP connect time between nodes, about one round trip).
- Grafana dashboards as code: `Continuum / Nodes`, `Continuum / QoS app` (with the agent's placement, policy and migrations), `Continuum / Network`.
- `make verify`: checks the three layers (35 checks for the 7-node topology) and compares the measured median latency of every link with its design value.
- Reproducible versions: images pinned by digest, exact Python dependencies.

**Node identity**

Nodes are identified by labels, not by container names.

| Kubernetes label | Prometheus label | Meaning | Example |
|---|---|---|---|
| `continuum/name` | `continuum_node` | Logical node name | `edge-1` |
| `continuum/tier` | `continuum_tier` | Continuum level | `edge`, `fog`, `cloud` |
| `continuum/profile` | `continuum_profile` | Hardware class | `rpi`, `gateway`, `vm` |
| `continuum/type` | `continuum_type` | Emulated or real | `sim`, `real` |
| `continuum/parent` | (not exported) | Fog node an edge node hangs from | `fog-1` |

**Tested with:** Terraform v1.17.2, k3d v5.9.0 (k3s v1.35.5), kubectl v1.36.1, k6 v2.4.0, SPADE 4.1.4.

**Known limitations**

- The scheduler sees the full host capacity on every node; the real limits are enforced by cgroups.
- All nodes share the same physical CPU, so heterogeneity is in quota, not in speed.
- All nodes of a tier share one profile, and the same-tier link values are assumptions.
- Application QoS is measured on the server side and does not include network latency.
- The latency probe measures TCP connect time: the median is the link latency; lost packets only show up in the tail (p99) and in the failure counter.
- System pods (CoreDNS, metrics-server) run on the control plane only.
- One application with one replica: the whole application moves, and a migration recreates the pod (no live migration).
- The agent's target rules are simple (`sibling`, `parent` or a fixed node); a general selection by hierarchy, link latency and free CPU is planned.
- One load generator (k6 on the control plane).

## 1. Prerequisites

You need all of the following **before** running any `make` target.

| Tool | Why | Check |
|---|---|---|
| Docker Engine 24+ (or Docker Desktop) | runs every container, and k3d nodes | `docker version` |
| Docker Compose v2 | `docker compose ...` (not the old `docker-compose`) | `docker compose version` |
| k3d 5.x | local Kubernetes in Docker | `k3d version` |
| kubectl | talk to the cluster | `kubectl version --client` |
| Terraform 1.5+ | creates the plane under test | `terraform version` |
| make, git, curl | automation and scripts | `make --version` |
| GitHub CLI (optional) | only to publish the repo | `gh --version` |

Resources: about 4 CPU cores and 6 GB of free RAM are recommended. Free host ports: `3000`, `4317`, `4318`, `5222`, `5280`, `9090`, plus the k3d API port.

### Windows (WSL 2)

1. Install Docker Desktop and make sure it is **running**.
2. In Docker Desktop go to *Settings → Resources → WSL Integration*, enable your default distro and your specific distro (for example Ubuntu), then *Apply & Restart*.
3. Your distro must be WSL **version 2**: run `wsl -l -v` in PowerShell, and if needed `wsl --set-version <distro> 2`.
4. Open a new WSL terminal and verify `docker version` and `docker compose version` work.
5. **Keep this repo inside the Linux filesystem** (for example `~/macon-testbed`), not under `/mnt/c/...`. Bind mounts and volumes are much slower and may hit permission errors on `/mnt/c`.

If you see `The command 'docker' could not be found in this WSL 2 distro`, step 2 is missing.

### Linux

Install Docker Engine and the Compose plugin from the official Docker docs, and add your user to the `docker` group (`sudo usermod -aG docker $USER`, then log out and back in).

### macOS

Install Docker Desktop. Everything else (k3d, kubectl) can come from Homebrew: `brew install k3d kubectl`.

### Installing k3d and kubectl (Linux / WSL)

```bash
curl -s https://raw.githubusercontent.com/k3d-io/k3d/main/install.sh | bash
sudo snap install kubectl --classic   # or download the binary from kubernetes.io
```

You can verify everything at once with:

```bash
make preflight
```

## 2. Quick start

```bash
cp .env.example .env     # edit: change every "change-me" secret
make up                  # ejabberd, otel-collector, prometheus, grafana + XMPP accounts
make cluster-up          # Terraform: k3d cluster (edge/fog/cloud), limits, latency, OTel agents
make apps-up            # QoS app + agent ServiceAccount and kubeconfig (needs the cluster)
make verify             # end-to-end checks (35 for 7 nodes)
make load-run           # one k6 load ramp, streams the log (~2.5 min)
make agent-up           # MACON agent (section 4)
```

| Service | URL |
|---|---|
| Grafana | http://localhost:3000 |
| Prometheus | http://localhost:9090 |
| ejabberd admin | http://localhost:5280/admin |
| OTLP endpoint (for apps) | `localhost:4317` (gRPC), `localhost:4318` (HTTP) |

Stop without losing data: `make down`. Remove the cluster: `make cluster-down`. Wipe **everything**, volumes included: `make nuke`.

## 3. What persists (and what doesn't)

See [`docs/persistence.md`](docs/persistence.md). In short:

- **In git**: all configs and Grafana dashboards (`management/grafana/dashboards/*.json`).
- **`./results/<run-id>/`**: experiment output. Keep it, it is the most important data.
- **Docker volumes** (survive `make down`): `prometheus-data`, `ejabberd-db`, `grafana-data`, `agent-data`.
- **Ephemeral**: the OTel collector, the k3d cluster and its pods.

Useful commands:

```bash
make snapshot RUN=exp001   # Prometheus snapshot + git SHA into results/exp001
make backup                # tar.gz of all volumes into ./backups/
```

## 4. MACON agent and experiments

The agent lives in `agent/` and is documented in [`agent/README.md`](agent/README.md) (MAPE-K loop, how to write a policy, events, environment). Its XMPP account is `XMPP_AGENTS` in `.env`; its Kubernetes access is the `macon-agent` ServiceAccount created by `make apps-up`.

### Running an experiment

```bash
make experiment RUN=c2-thr-parent POLICY=threshold PARAMS='{"target": "parent"}' \
                PROFILE=onoff-long SEEDS="1 2 3 4 5" ALIGN_MIN=15
```

Every run, with id `<RUN>-s<seed>-r<k>`, goes through five stages and writes into `results/<run-id>/`:

| Stage | What it does | Output |
|---|---|---|
| prepare | Stops load and agent, starts a fresh app pod on `APP_NODE` (default `edge-1`), waits until the app and every node are idle, writes `agent/policy.conf`, starts the agent with `RUN_ID` | `manifest.json` (git SHA, policy, baseline) |
| load | k6 Job with the schedule of `PROFILE` + seed | `load-schedule.json`, `k6.log`, `k6-summary.json`, `load.json` |
| collect | Prometheus series of the run window, node limits, versions | `series.csv`, `manifest.json` completed |
| summary | QoS, migrations (detection, ready and recovery times), cost J | `summary.json` |
| plot | Load, p95, placement and CPU over time | `qos.png`, `qos.pdf` |

The agent also writes `events.jsonl`. `make experiment` refuses to run with uncommitted changes (`ALLOW_DIRTY=1` for tests), so each result can be traced to a commit. Runs paired by seed see exactly the same load. `ALIGN_MIN=15` starts each load at the next quarter hour, so runs are easy to find in Grafana.

Load profiles (`make load-profiles`):

| Profile | Load |
|---|---|
| `ramp` | 5 -> 12 -> 25 -> 5 req/s in 2.5 min, the same for every seed |
| `onoff` | square wave between light and saturating load |
| `onoff-long` | `onoff` with 5 bursts (9-12 min) |
| `mixed` | baseline, spike, plateau, sine and random walk |

Cost of a run (`experiments/cost.json`, in seconds-of-violation equivalents):

J = 1.0 x SLO violation (s, server p95 > 300 ms) + 0.1 x lost requests + 10 x migrations + 0.01 x resource (tier cost x s: edge 1, fog 2, cloud 4)

```bash
make experiments-table                            # every run -> results/summary.csv, mean ± sd per policy
make compare A=c2-passive B=c2-thr-parent         # paired figure + exact Wilcoxon test
```

### Example result

Passive (never migrates) against `threshold` with target `parent` (edge-1 -> fog-1 and back), profile `onoff-long`, seeds 1-5, paired:

| | Passive | Threshold (parent) |
|---|---|---|
| Cost J | 557 ± 67 | **328 ± 49** |
| SLO violation (s) | 452 ± 32 | **218 ± 34** |
| Lost requests | 979 ± 352 | **439 ± 169** |
| Migrations | 0 | 5.6 ± 0.9 |

Threshold lowered J in 5 of 5 seeds (median -43 %; exact Wilcoxon p = 0.031 one-sided). It is still reactive: it leaves after the queue has built up and returns home just before the next burst, which is the case for a proactive policy (v0.7.0).

### Oncology imaging pipeline (v0.5.0)

A more realistic application in `apps/onco-pipeline` (design in [`apps/onco-pipeline/DESIGN.md`](apps/onco-pipeline/DESIGN.md)): a scanner on edge-1 sends imaging studies over MQTT through ingest, assembler, analysis, triage and archive. `analysis` is stateful and migrable; the rest stay put. The pipeline publishes its own QoS, `onco_app_qos` (0-1), which the agent reads together with the node metrics.

```bash
scripts/onco-up.sh                                   # build, import and (re)deploy the pipeline
PROFILE=onoff-long SEED=1 RUN=<run> scripts/onco-load.sh   # one load run (scanner Job)
```

The agent runs with `agent/app-onco.conf`, `agent/metrics-onco.conf` and the `qos_threshold` policy: it acts when the application QoS stays under 0.8, picks the slowest migrable component, and moves it to the node with the most free CPU and acceptable latency. Per-run collection, figures and the paired comparison: `scripts/onco-collect.py`, `scripts/plot-onco.py`, `scripts/onco-compare-n.py`; raw series per run: `scripts/prom-export-runs.py`. `tools/results-viewer/` opens a Prometheus snapshot with Grafana offline (dashboard `Continuum / Onco`).

Result, no agent against `qos_threshold`, profile `onoff-long`, seeds 1-10, paired (exact Wilcoxon, two-sided):

| | No agent | qos_threshold | p |
|---|---|---|---|
| Mean application QoS | 0.85 | **0.91** | 0.006 |
| Time with QoS < 0.8 (s) | 236 | **123** | 0.014 |
| End-to-end p95 (s) | 55 | **43** | 0.010 |

The agent was better in 9 of 10 seeds, with 3.5 migrations per run (24 MiB of state moved, 3.2 s until ready) and no study lost.

### Multi-agent coordination (v0.6.0)

Two hospitals share the continuum, each with its own pipeline and its own agent; cloud-1 is shared and has a monitor-only agent:

| Site | Namespace | Nodes it manages and offers | Agent |
|---|---|---|---|
| Hospital A | `hosp-a` | fog-1, edge-1, edge-2 | `agent-a` |
| Hospital B | `hosp-b` | fog-2, edge-3, edge-4 | `agent-b` |
| Cloud | - | cloud-1 | `agent-cloud` (no app; only answers requests) |

An agent first looks for a node in its own site. If none fits, it negotiates with the others using FIPA Contract Net over XMPP (`agent/cnp.py`, policy `qos_cnp`; protocol in [`agent/README.md`](agent/README.md)): it asks for a node, the peers offer one or refuse, it accepts the best offer, moves the component and confirms; the host keeps the node reserved until the component leaves. The negotiation runs in the Plan phase of the requester's MAPE loop; answering requests is a separate behaviour.

```bash
SITE=a scripts/onco-up.sh; SITE=b ANALYSIS_CPU_S=6 scripts/onco-up.sh
kubectl apply -f k8s/apps/hosp-a-services.yaml     # other services of hospital A on fog-1
MAS_COORD=1 CNP_MIN_FIT=0.5 make mas-up RUN=mas001 POLICY=qos_cnp
SITE=b PROFILE=onoff-long SEED=1 RUN=mas001-b scripts/onco-load.sh &
SITE=a PROFILE=onoff-long SEED=1 RUN=mas001-a scripts/onco-load.sh
make mas-stop
```

Grafana dashboard `Continuum / MAS (multi-agent)`: a table of migrations (what moved, from where to where, and why), a table of the messages between agents (who said what to whom), message and negotiation counts, QoS per hospital, node CPU and placement. The agents' events (`results/*/events.jsonl`) reach it through Grafana Alloy and Loki, with a plain-language sentence for each one (`agent/narrate.py`).

In the validation run (seed 1), hospital B moves `analysis` to cloud-1, then hospital A, whose fog also hosts other services, negotiates hospital B's fog-2 and moves there; B returns home only after A leaves. Limitations: the agents run in the management plane (their messages do not cross the emulated links), and the sites and the nodes each agent offers are fixed in `compose.yaml` (generated from a scenario in v0.7.0).

### Scenarios and the 4-arm comparison (v0.7.0)

One scenario file describes the topology, the domains, the applications with their QoS and load, the agents' policy and the experiment (arms x seeds). The `macon` CLI builds everything from it and runs the experiment ([`docs/scenario.md`](docs/scenario.md)):

```bash
python3 -m macon topology scenarios/ub-4arms.yaml   # preview nodes, domains, links (applies nothing)
python3 -m macon up       scenarios/ub-4arms.yaml   # cluster (if it differs) + apps + agents
python3 -m macon run      scenarios/ub-4arms.yaml   # every arm x seed -> results/<scenario>-<arm>-s<seed>/
python3 -m macon report   scenarios/ub-4arms.yaml   # per-run QoS, migrations, cost; arms paired by seed (Wilcoxon)
```

Agents run as pods (namespace `macon-agents`), one per domain plus a monitor-only agent per cloud node, and coordinate with Contract Net over XMPP. The general application is a µBench-style service graph (`apps/ubench/`); every app exposes the same QoS gauge `app_qos` (0-1). The proactive policy (`agent/policies/proactive.py`) migrates when a decision tree (`ml/`, trained on runs without agents) predicts a QoS breach within 30 s.

Result (`scenarios/ub-4arms.yaml`, seeds 11-20 unseen by the model, n = 10 per arm; median, paired exact Wilcoxon; details and figures in [`docs/results/ub-4arms/`](docs/results/ub-4arms/)):

| Arm | Mean QoS | Time QoS < 0.8 | Migrations | Cost |
|---|---|---|---|---|
| No agent | 0.579 | 358 s | 0 | 631 |
| Cloud (static) | 0.992 | 0 s | 0 | 1788 |
| Reactive | 0.858 | 152 s | 6 | 1016 |
| Proactive | **0.954** | **40 s** | 6 | 1097 |

The proactive agent beats the reactive one in all 10 seeds (QoS +0.091, 115 s less below the target; p = 0.002) and reaches 96 % of the static-cloud QoS at 39 % less cost. The host slept for 5 min during one reactive run (seed 12); without that seed (n = 9, as `macon report` does by default since it detects stalls) the conclusions hold and the proactive agent's extra cost, +8 %, is consistent (9/9 seeds, p = 0.004).

![QoS per run, paired by seed (seed 12 excluded: host sleep)](docs/results/ub-4arms/figures-excl-s12/fig1_qos_paired.png)

## 5. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `docker: command not found` in WSL | Enable WSL integration in Docker Desktop (section 1) |
| `Cannot connect to the Docker daemon` | Docker Desktop/daemon is not running |
| `k3d: command not found` | Install k3d (section 1) |
| `port is already allocated` | Another process uses that port; stop it or edit the port mapping in `compose.yaml` |
| No metrics from the cluster in Prometheus | Check `kubectl -n observability logs ds/otel-agent-edge-1`; pods reach the host through `host.k3d.internal:4317` |
| ejabberd unhealthy | `docker compose logs ejabberd`; the XMPP domain in `management/ejabberd/ejabberd.yml` must match `XMPP_DOMAIN` |

## Security note

The default ejabberd config has no TLS and open in-band registration. It is meant for an isolated test machine, **not** for production or a public network.
