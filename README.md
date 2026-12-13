# MACON testbed

Reproducible testbed for MACON experiments: multi-agent systems (SPADE, MAPE-K) that keep applications at a good QoS by moving their components across an emulated edge-fog-cloud continuum. It is split into two planes:

- **Management plane** (docker compose, configs in `management/`): ejabberd (XMPP), OpenTelemetry Collector, Prometheus, Grafana, Loki and Alloy.
- **Plane under test**: a local Kubernetes cluster (k3d, created by the `macon` CLI, `macon/infra/`) with a hierarchy of edge, fog and cloud nodes. Each node has its own CPU/memory limits and per-link network latency, and runs an OpenTelemetry agent and a latency probe. The applications and the MACON agents (one per domain, as pods) run here.

![MACON testbed architecture: management plane (docker compose) and plane under test (k3d + macon), with metrics, agent messages, deployment and migration flows](docs/img/architecture.svg)

One scenario file (`scenarios/*.yaml`) describes an experiment: the topology, the domains, the applications with their QoS and load, the agents' policy, and the arms and seeds to compare. The `macon` CLI builds everything from it, runs it and reports the paired comparison.

## Project status

**Current version:** `v0.10.6` (2026-12-13)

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
| `v0.8.0` | Bring your own application: generic `container` app type declared in the scenario (image, components, load endpoint), node and link profiles in the scenario, guide and template, `macon validate` checks the QoS contract, several apps per agent | Done |
| `v0.9.0` | Infrastructure in Python (no Terraform needed: `macon/infra/`, `macon/workloads.py`), `infra:` block with backends `k3d` (emulated) and `existing` (bring your own cluster), AWS module for users (`deploy/aws/`, validated offline only), architecture diagram, LICENSE (Apache-2.0) and CITATION.cff | Done |
| `v0.10.0` | Packaging: `pip install macon-testbed` (TestPyPI; `macon doctor/init/stack/up/run/report/down`), `macon-agent` library usable on real clusters, multi-arch images on GHCR (`images: {source: registry}`, digests in `macon/images.lock.yaml`) | Done |
| `v0.10.1` | Agent on SPADE 4.3.0 (upstream slixmpp): the agent image is multi-arch again (amd64 + arm64, e.g. Raspberry Pi); `macon run` fails a run, and stops the series, when an agent pod is missing, restarted or never logged in | Done |
| `v0.10.2` | `macon selftest` (every prerequisite, the cluster, leftovers of earlier runs, node memory, the agent's tests, one smoke run; `--clean` fixes what it can); `macon suite` runs the paper's experiments for any application, resumes after a stop and checks each step against the expected pattern ([docs/paper-suite.md](docs/paper-suite.md), [docs/reference-results.md](docs/reference-results.md)); `macon up` / `run` refuse leftovers of other scenarios; the µBench example app `ub1` is now `chain` (model `tree-chain-h30`); the oncology app stays in the repo but is no longer in the package | Done |
| `v0.10.3` | `macon tools install`: the pinned k3d, kubectl and docker buildx without sudo (sha256 checked, versions in `macon/tools.lock.yaml`), `macon doctor` points to it and warns on untested versions; quiet output by default (docker, k3d and compose only show their last lines when they fail; `macon -v` shows everything); an interrupted cluster creation no longer stops `macon selftest --clean` | Done |
| `v0.10.4` | `macon setup`: checks the machine and installs what is missing (Docker Engine + compose v2 with apt, the docker group, curl, the tested k3d / kubectl / buildx), asking first; one-line installer `scripts/install.sh` (Python venv package, venv, macon, then `macon setup`); progress on long steps: bars with % for the load, settling and recovery, a counter with the usual duration for cluster creation, image builds and apt, `[i/N]` steps in the self-test and the suite, and the time left in a series of runs | Done |
| `v0.10.5` | Images are downloaded into the nodes before a series of runs, with a % bar (a fresh machine started its first load 9 min late waiting for the k6 image; a migration to a node without the image would add the download to its recovery time); the load bar is timed from k6's real start and the manifest records it (`times.load_running`); `macon status` shows what the testbed is doing from any terminal; `macon doctor` checks free disk; the kubelet acts on disk pressure only when the disk is almost full (new clusters), and `macon selftest --clean` imports a missing local image again (`ErrImageNeverPull`); progress lines fit the terminal | Done |
| `v0.10.6` | Simpler install: you install the system prerequisites (Docker + compose v2, python3-venv: one apt line in docs/paper-suite.md), macon installs only what needs no sudo (`macon tools install`); `macon setup` and `scripts/install.sh` of v0.10.4 are removed (installing system packages from macon hid sudo prompts behind progress lines) | Done |
| `v1.0.0` | Several applications and topologies (paper release) | Planned |

> **New here?** Start with the [beginner's guide](docs/guide/README.md): what the testbed is, installing it, a first experiment, and your own scenarios.
>
> **Real machines or a cloud?** [docs/guide/04-cloud.md](docs/guide/04-cloud.md): bring your own Kubernetes cluster (`infra.backend: existing`) or build a continuum on AWS with [deploy/aws/](deploy/aws/README.md) (validated offline only, not run by the maintainers).

**Everyday commands**

| Goal | Command |
|---|---|
| Create everything from scratch (management, cluster, apps) | `make stack-up` |
| Check the three layers against the topology | `make verify` |
| Show the state of every layer | `make status` |
| Preview a scenario (nodes, domains, links) | `python3 -m macon topology scenarios/<name>.yaml` |
| Deploy a scenario (cluster if it differs, apps, agents) | `python3 -m macon up scenarios/<name>.yaml` |
| Run its experiment (every arm x seed) | `python3 -m macon run scenarios/<name>.yaml` |
| Medians per arm and paired comparison | `python3 -m macon report scenarios/<name>.yaml` |
| Remove a scenario's agents and apps | `python3 -m macon down scenarios/<name>.yaml` |
| Stop everything, keep the data (volumes) | `make stack-down` |
| Delete everything, volumes included (asks for confirmation) | `make stack-nuke` |
| Run one k6 load from a profile and seed (v0.3 app) | `make load-run PROFILE=onoff SEED=3` |
| List every target | `make` |
| Preview the nodes and links of a topology / what `cluster-up` would change | `make topology` / `make cluster-plan` |

Each layer also has its own commands, so one layer can be recreated without touching the others:
`make up` / `make down` (management plane), `make cluster-up` / `make cluster-down` (plane under test, `macon/infra/`), `make apps-up` / `make apps-down` (the v0.3 QoS app, `macon/workloads.py`).

**Repository layout**

| Folder | What |
|---|---|
| `agent/` | The MACON agent: MAPE loop, Contract Net, policies ([`agent/README.md`](agent/README.md)) |
| `macon/` | The `macon` CLI: scenarios, app and agent plug-ins, runner, report |
| `scenarios/` | Scenario files ([`docs/scenario.md`](docs/scenario.md)) |
| `apps/` | Applications under test: `ubench` (general, [`apps/ubench/README.md`](apps/ubench/README.md)), `qos-app` (v0.3), `onco-pipeline` (v0.5); the QoS contract and SDK for your own app ([`apps/sdk/README.md`](apps/sdk/README.md)) and an example (`apps/examples/hello`) |
| `loadgen/` | k6 script and load profiles |
| `ml/` | Breach predictor of the proactive policy ([`ml/README.md`](ml/README.md)) |
| `macon/infra/` | the plane under test in Python: k3d cluster, limits, netem, OTel agents (`k3d.py`, `incluster.py`, `defaults.py`) |
| `macon/workloads.py` | the v0.3 QoS app layer (`make apps-up` / `apps-down`) |
| `infra/.generated/`, `workloads/.generated/` | generated files: kubeconfigs, k3d config, state (git-ignored) |
| `k8s/` | Kubernetes manifests (OTel agents, netprobe, the v0.3 app, agent RBAC) |
| `deploy/aws/` | optional Terraform module: a MACON continuum on AWS for users ([`deploy/aws/README.md`](deploy/aws/README.md)) |
| `management/` | Configs of the management plane services (Grafana dashboards as code in `management/grafana/dashboards/`) |
| `tools/` | Latency probe (`netprobe`) and offline results viewer |
| `scripts/` | Make helpers, experiment and plotting scripts |
| `docs/` | Contracts and published results ([`docs/results/`](docs/results/)) |
| `experiments/` | Cost weights of the v0.4 experiments |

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

**What works in v0.7.0**

- Plane under test with configurable edge, fog and cloud nodes: CPU/memory limits, per-link latency, jitter and loss.
- Scenarios: one file deploys the infrastructure, the applications and the agents, and defines the experiment (arms x seeds, arm order rotated per seed, one manifest per run, stall detection).
- Applications with a common QoS contract (`app_qos`, 0-1): `ubench`, a µBench-style microservice graph (CPU, memory, I/O, state, migrable components), plus the v0.3 `qos-app` and the v0.5 oncology pipeline.
- k6 load profiles generated from a seed: the same seed gives the same load in every arm.
- MACON agents as pods, one per domain plus a monitor-only agent per cloud node, with least-privilege ServiceAccounts; Contract Net over XMPP to borrow nodes of other domains. Policies are hot-swappable: `passive`, `reactive`, `proactive` (decision tree, `ml/`), and the older ones in `agent/policies/legacy/`. See [`agent/README.md`](agent/README.md).
- `macon report`: QoS levels, migrations, cost by tier, and every pair of arms compared seed by seed (exact Wilcoxon). Published result and figures: [`docs/results/ub-4arms/`](docs/results/ub-4arms/).
- Inter-node latency probe (TCP connect time between nodes, about one round trip).
- Grafana dashboards as code: `Continuum / Scenario run`, `MAS (multi-agent)`, `Nodes`, `Network`, `QoS app`, `onco-pipeline`; agent events with a plain-language sentence through Alloy and Loki.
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

**Tested with:** k3d v5.9.0 (k3s v1.35.5), kubectl v1.36.1, docker buildx v0.39.0, k6 v2.4.0, SPADE 4.3.0 (pinned tools: `macon/tools.lock.yaml`).

**Known limitations**

- The scheduler sees the full host capacity on every node; the real limits are enforced by cgroups.
- All nodes share the same physical CPU, so heterogeneity is in quota, not in speed.
- The link values are design assumptions. Node and link profiles default to `macon/infra/defaults.py`; a scenario can override them per tier, per relation and per node (`scenarios/hetero.yaml`).
- Application QoS is measured at the entry service and does not include the client's network.
- The latency probe measures TCP connect time: the median is the link latency; lost packets only show up in the tail (p99) and in the failure counter.
- The netem rules live in the node containers' network namespaces and are lost when Docker or the host restarts: re-apply them with `make netem-reapply`.
- System pods (CoreDNS, metrics-server) run on the control plane only.
- A migration recreates the pod (no live migration); an agent manages every app of its domain and moves one component at a time across them (lowest `agents.per_app` priority, then worst QoS, first).
- One load generator (k6 on the control plane).
- The `existing` backend and the AWS module (`deploy/aws/`) have not been run on real infrastructure by the maintainers (unit tests and `terraform validate` only). On a real cluster the images come from a registry (`images.source: registry`, docs/scenario.md "Images"): the multi-arch GHCR images of `.github/workflows/images.yml`, pinned in `macon/images.lock.yaml` once published (until then the digests are empty and manifests fall back to tags with a warning).

## Running the paper's experiments

To reproduce the paper's experiments with your own application on another
machine, follow [docs/paper-suite.md](docs/paper-suite.md) step by step: install
from TestPyPI, `macon selftest`, describe your app, `macon suite run`. Every step
is checked automatically. [docs/reference-results.md](docs/reference-results.md)
shows the results of a first full run and what yours should look like.

## 1. Prerequisites

You need all of the following **before** running any `make` target.

| Tool | Why | Check |
|---|---|---|
| Docker Engine 24+ (or Docker Desktop) | runs every container, and k3d nodes | `docker version` |
| Docker Compose v2 | `docker compose ...` (not the old `docker-compose`) | `docker compose version` |
| k3d 5.x | local Kubernetes in Docker | `k3d version` |
| kubectl | talk to the cluster | `kubectl version --client` |
| make, git, curl | automation and scripts | `make --version` |
| Python 3.10+ with PyYAML | the `macon` CLI (`pip install -r macon/requirements.txt`) | `python3 -c 'import yaml'` |
| Terraform 1.5+ (optional) | only the AWS module in `deploy/aws/`; the local testbed does not use it | `terraform version` |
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

With the `macon` CLI installed (`pip install macon-testbed`, or `python3 -m macon` in a checkout):

```bash
macon tools install    # the tested k3d, kubectl and docker buildx, sha256 checked, no sudo
macon tools status     # which k3d / kubectl / buildx are used, and whether they are the tested versions
```

They go to the venv's `bin/` (else `~/.local/bin`; buildx to `~/.docker/cli-plugins`). By hand instead:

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
make cluster-up          # k3d cluster (edge/fog/cloud), limits, latency, OTel agents (macon infra up)
make apps-up            # v0.3 QoS app + agent ServiceAccount (needs the cluster)
make verify             # end-to-end checks (35 for 7 nodes)

python3 -m macon selftest --quick                 # is everything ready? PASS / WARN / FAIL (about 1 min)
python3 -m macon selftest                         # ... plus one smoke run end to end (about 15 min)

python3 -m macon up  scenarios/e2e-ubench.yaml    # µBench app + agents of a scenario (section 4)
python3 -m macon run scenarios/e2e-ubench.yaml    # its arms x seeds -> results/
python3 -m macon report scenarios/e2e-ubench.yaml
```

| Service | URL |
|---|---|
| Grafana | http://localhost:3000 |
| Prometheus | http://localhost:9090 |
| ejabberd admin | http://localhost:5280/admin |
| OTLP endpoint (for apps) | `localhost:4317` (gRPC), `localhost:4318` (HTTP) |

Stop without losing data: `make down`. Remove the cluster: `make cluster-down`. Wipe **everything**, volumes included: `make stack-nuke`.

Without cloning (v0.10, TestPyPI for now; [docs/guide/01-install.md](docs/guide/01-install.md), Option A):

```bash
pip install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ macon-testbed
macon init ~/macon-ws && cd ~/macon-ws   # compose.yaml, .env with generated secrets, management/, scenarios/
macon doctor                             # prerequisites: PASS / WARN / FAIL
macon stack up                           # management plane + k3d cluster (no make needed)
macon up scenarios/example.yaml
```

Releases: [docs/packaging.md](docs/packaging.md).

## 3. What persists (and what doesn't)

See [`docs/persistence.md`](docs/persistence.md). In short:

- **In git**: all configs and Grafana dashboards (`management/grafana/dashboards/*.json`).
- **`./results/<run-id>/`**: experiment output. Keep it, it is the most important data (git-ignored).
- **`docs/results/<scenario>/`**: published results (report, per-run data, figures), in git.
- **Docker volumes** (survive `make down`): `prometheus-data`, `ejabberd-db`, `grafana-data`, `agent-data`.
- **Ephemeral**: the OTel collector, the k3d cluster and its pods.

Useful commands:

```bash
make snapshot RUN=exp001   # Prometheus snapshot + git SHA into results/exp001
make backup                # tar.gz of all volumes into ./backups/
```

## 4. MACON agents and experiments

The agent lives in `agent/` and is documented in [`agent/README.md`](agent/README.md) (MAPE-K loop, how to write a policy, Contract Net, events, environment). Experiments are described by scenarios ([`docs/scenario.md`](docs/scenario.md)); the earlier compose-based setups (v0.4-v0.6) are kept below to reproduce their results.

### Scenarios, agents as pods and the 4-arm comparison (v0.7.0)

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

### Earlier setups (v0.4.0-v0.6.0, agents in docker compose)

Before scenarios, the agents ran as compose services of the management plane with a kubeconfig, and the experiments were driven by `make` targets. They use the `legacy/` policies.


#### Single agent and `make experiment` (v0.4.0)

```bash
make experiment RUN=c2-thr-parent POLICY=legacy/threshold PARAMS='{"target": "parent"}' \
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

#### Example result

Passive (never migrates) against `threshold` with target `parent` (edge-1 -> fog-1 and back), profile `onoff-long`, seeds 1-5, paired:

| | Passive | Threshold (parent) |
|---|---|---|
| Cost J | 557 ± 67 | **328 ± 49** |
| SLO violation (s) | 452 ± 32 | **218 ± 34** |
| Lost requests | 979 ± 352 | **439 ± 169** |
| Migrations | 0 | 5.6 ± 0.9 |

Threshold lowered J in 5 of 5 seeds (median -43 %; exact Wilcoxon p = 0.031 one-sided). It is still reactive: it leaves after the queue has built up and returns home just before the next burst, which is the case for a proactive policy (v0.7.0).

#### Oncology imaging pipeline (v0.5.0)

A more realistic application in `apps/onco-pipeline` (design in [`apps/onco-pipeline/DESIGN.md`](apps/onco-pipeline/DESIGN.md)): a scanner on edge-1 sends imaging studies over MQTT through ingest, assembler, analysis, triage and archive. `analysis` is stateful and migrable; the rest stay put. The pipeline publishes its own QoS, `onco_app_qos` (0-1), which the agent reads together with the node metrics.

```bash
scripts/onco-up.sh                                   # build, import and (re)deploy the pipeline
PROFILE=onoff-long SEED=1 RUN=<run> scripts/onco-load.sh   # one load run (scanner Job)
```

The agent runs with `agent/app-onco.conf`, `agent/metrics-onco.conf` and the `legacy/qos_threshold` policy: it acts when the application QoS stays under 0.8, picks the slowest migrable component, and moves it to the node with the most free CPU and acceptable latency. Per-run collection, figures and the paired comparison: `scripts/onco-collect.py`, `scripts/plot-onco.py`, `scripts/onco-compare-n.py`; raw series per run: `scripts/prom-export-runs.py`. `tools/results-viewer/` opens a Prometheus snapshot with Grafana offline (dashboard `Continuum / Onco`).

Result, no agent against `legacy/qos_threshold`, profile `onoff-long`, seeds 1-10, paired (exact Wilcoxon, two-sided):

| | No agent | qos_threshold | p |
|---|---|---|---|
| Mean application QoS | 0.85 | **0.91** | 0.006 |
| Time with QoS < 0.8 (s) | 236 | **123** | 0.014 |
| End-to-end p95 (s) | 55 | **43** | 0.010 |

The agent was better in 9 of 10 seeds, with 3.5 migrations per run (24 MiB of state moved, 3.2 s until ready) and no study lost.

#### Multi-agent coordination (v0.6.0)

Two hospitals share the continuum, each with its own pipeline and its own agent; cloud-1 is shared and has a monitor-only agent:

| Site | Namespace | Nodes it manages and offers | Agent |
|---|---|---|---|
| Hospital A | `hosp-a` | fog-1, edge-1, edge-2 | `agent-a` |
| Hospital B | `hosp-b` | fog-2, edge-3, edge-4 | `agent-b` |
| Cloud | - | cloud-1 | `agent-cloud` (no app; only answers requests) |

An agent first looks for a node in its own site. If none fits, it negotiates with the others using FIPA Contract Net over XMPP (`agent/cnp.py`, policy `legacy/qos_cnp`; protocol in [`agent/README.md`](agent/README.md)): it asks for a node, the peers offer one or refuse, it accepts the best offer, moves the component and confirms; the host keeps the node reserved until the component leaves. The negotiation runs in the Plan phase of the requester's MAPE loop; answering requests is a separate behaviour.

```bash
SITE=a scripts/onco-up.sh; SITE=b ANALYSIS_CPU_S=6 scripts/onco-up.sh
kubectl apply -f k8s/apps/hosp-a-services.yaml     # other services of hospital A on fog-1
MAS_COORD=1 CNP_MIN_FIT=0.5 make mas-up RUN=mas001 POLICY=legacy/qos_cnp
SITE=b PROFILE=onoff-long SEED=1 RUN=mas001-b scripts/onco-load.sh &
SITE=a PROFILE=onoff-long SEED=1 RUN=mas001-a scripts/onco-load.sh
make mas-stop
```

Grafana dashboard `Continuum / MAS (multi-agent)`: a table of migrations (what moved, from where to where, and why), a table of the messages between agents (who said what to whom), message and negotiation counts, QoS per hospital, node CPU and placement. The agents' events (`results/*/events.jsonl`) reach it through Grafana Alloy and Loki, with a plain-language sentence for each one (`agent/narrate.py`).

In the validation run (seed 1), hospital B moves `analysis` to cloud-1, then hospital A, whose fog also hosts other services, negotiates hospital B's fog-2 and moves there; B returns home only after A leaves. Limitations: the agents run in the management plane (their messages do not cross the emulated links), and the sites and the nodes each agent offers are fixed in `compose.yaml`. Both are solved in v0.7.0 (agents as pods, generated from a scenario).

### Bring your own application (v0.8.0)

- **`type: container`**: declare your app's components in a spec (images pinned by digest, or a local `build`; port, migrable components, the endpoint the load hits). The app exports the QoS contract (`app_qos` and a few metrics, [`apps/sdk/README.md`](apps/sdk/README.md); Python SDK in `apps/sdk/python`). Example: `apps/examples/hello`, `scenarios/byoa-hello.yaml`.
- **Node and link profiles in the scenario**: `topology.tier_profiles`, `topology.link_profiles` and per-node `cpus` / `memory_mb` / `profile` (`topology.nodes`, or on `fogs.<fog>`), merged over the `macon/infra/defaults.py` defaults (`scenarios/hetero.yaml`). A changed CPU quota needs its own profile name; the agents receive the `{profile: cores}` table. `python3 -m macon verify scenarios/<x>.yaml` checks the cluster against the scenario's limits and design RTTs.
- **Guide and check**: [`docs/bring-your-own-app.md`](docs/bring-your-own-app.md), templates in `scenarios/templates/`; `python3 -m macon validate scenarios/<x>.yaml --live` checks in Prometheus that the deployed apps export the contract.
- **Several apps per agent**: the domain agent manages every app of its domain (`agents.per_app.<app>: {priority, params}`), one migration at a time across them; capacity and Contract Net offers are counted across its apps. Single-app runs behave as in v0.7.

Checks on the cluster (one seed each; they validate the mechanisms, figures and data in `docs/results/`):

| Scenario | What it shows | No agent | Reactive |
|---|---|---|---|
| [`byoa-hello`](scenarios/byoa-hello.yaml) | an app declared only in YAML (`type: container`), the agent moves its migrable component | QoS 0.644 | **0.963** (1 migration) |
| [`two-apps`](docs/results/two-apps/) | one agent, two apps competing for fog-1; one migration at a time, the second app goes elsewhere | chain 0.495, hello 0.646 | **0.845, 0.757** |
| [`hetero`](docs/results/hetero/) | nodes and links of one tier differ; `macon verify` checks them; the agent picks the 2-core edge-2 | QoS 0.389 | **0.934** (1 migration) |

The two-apps test found a ping-pong (a component left a node again before its QoS window had renewed): the dwell time now counts from Ready on the target, and a component does not return within `revisit_s` (300 s) to a node it just left, except home. This also changes single-app decisions; the v0.7 numbers are reproduced at tag `v0.7.0`.

## 5. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `docker: command not found` in WSL | Enable WSL integration in Docker Desktop (section 1) |
| `Cannot connect to the Docker daemon` | Docker Desktop/daemon is not running |
| `k3d: command not found` | Install k3d (section 1) |
| `port is already allocated` | Another process uses that port; stop it or edit the port mapping in `compose.yaml` |
| No metrics from the cluster in Prometheus | Check `kubectl -n observability logs ds/otel-agent-edge-1`; pods reach the host through `host.k3d.internal:4317` |
| Measured link latency far below the design, `make verify` latency FAIL | The netem rules were lost (Docker or host restart): `make netem-reapply` |
| `macon up` / `macon run`: "leftovers of earlier runs or other scenarios" | Apps or agents of another scenario (or the legacy `make apps-up` app) still hold CPU and memory on the nodes: `macon up <scenario> --yes` or `macon selftest --clean` removes them |
| `macon up`: `rollout failed: timed out waiting for the condition` | A node is out of memory, usually because of leftovers: `macon selftest --quick` shows them and the node memory |
| Before a long experiment | `scripts/selftest.sh` (or `macon selftest`): prerequisites, management plane, cluster and netem, leftovers, node memory, the agent's tests in its image, and one smoke run; each FAIL says what to run |
| `macon report` drops a seed ("testbed stalled") | The host slept or froze during that run (e.g. a laptop on battery): disable sleep during long experiments and run that seed again |
| ejabberd unhealthy | `docker compose logs ejabberd`; the XMPP domain in `management/ejabberd/ejabberd.yml` must match `XMPP_DOMAIN` |

## Security note

The default ejabberd config has no TLS and open in-band registration. It is meant for an isolated test machine, **not** for production or a public network.

## License and citation

Apache License 2.0 ([`LICENSE`](LICENSE)). If you use the testbed, please cite it with [`CITATION.cff`](CITATION.cff) (GitHub's "Cite this repository" button). The reference of the accompanying paper will be added here once it is published.
