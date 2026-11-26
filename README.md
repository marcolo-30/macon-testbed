# MACON testbed

Reproducible testbed for MACON experiments, split into two planes:

- **Management plane** (docker compose): ejabberd (XMPP) + OpenTelemetry Collector + Prometheus + Grafana + your SPADE agent.
- **Plane under test**: a local Kubernetes cluster (k3d, created with Terraform) with `edge-1`, `fog-1` and `cloud-1` nodes. Each node has its own CPU/memory limits and network latency, and runs an OpenTelemetry agent that ships metrics to the collector.

```
┌─ MANAGEMENT PLANE (docker compose) ─────┐        ┌─ PLANE UNDER TEST (k3d + Terraform) ───┐
│ SPADE agent ←→ XMPP (ejabberd)          │        │ edge-1 edge-2   edge-3 edge-4          │
│ OTel Collector → Prometheus → Grafana   │ ◄───── │     fog-1           fog-2              │
│ ./results (experiment output)           │  OTLP  │            cloud-1                     │
│                                         │ ─────► │ OTel agent + netprobe on every node    │
└─────────────────────────────────────────┘ kube   └────────────────────────────────────────┘
                                            config
```

## Project status

**Current version:** `v0.3.1` (2026-11-26)

| Tag | Milestone | Status |
|---|---|---|
| `v0.1.0` | Management plane + k3d cluster with edge/fog/cloud workers (Terraform) | Done |
| `v0.2.0` | Per-link network latency, connected planes, node metrics in Grafana, logical node names | Done |
| `v0.3.0` | QoS application, k6 load generator, inter-node latency probe, pinned versions | Done |
| `v0.3.1` | Configurable hierarchical topology (fog groups, edges per fog), one-command `stack-up`/`stack-down`/`status`, `make verify` | Done |
| `v0.4.0` | Adapted MACON agent + migration actuator | Planned |
| `v1.0.0` | First complete, reproducible experiment (paper release) | Planned |

**Everyday commands**

| Goal | Command |
|---|---|
| Create everything from scratch (management, cluster, apps) | `make stack-up` |
| Check the three layers against the topology | `make verify` |
| Show the state of every layer | `make status` |
| Stop everything, keep the data (volumes) | `make stack-down` |
| Delete everything, volumes included (asks for confirmation) | `make stack-nuke` |
| Run one k6 load ramp (about 2.5 min) | `make load-run` |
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

**What works in v0.3.1**

- Plane under test with configurable edge, fog and cloud nodes: CPU/memory limits, per-link latency, jitter and loss.
- Synthetic QoS application: each request consumes a configurable amount of CPU time, so request latency degrades when the node is saturated.
- k6 load ramp that drives `edge-1` past its CPU quota.
- Inter-node latency probe (TCP connect time between nodes, about one round trip).
- Grafana dashboards as code: `Continuum / Nodes`, `Continuum / QoS app`, `Continuum / Network`.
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

**Tested with:** Terraform v1.17.2, k3d v5.9.0 (k3s v1.35.5), kubectl v1.36.1, k6 v2.4.0.

**Known limitations**

- The scheduler sees the full host capacity on every node; the real limits are enforced by cgroups.
- All nodes share the same physical CPU, so heterogeneity is in quota, not in speed.
- All nodes of a tier share one profile, and the same-tier link values are assumptions.
- Application QoS is measured on the server side and does not include network latency.
- The latency probe measures TCP connect time: the median is the link latency; lost packets only show up in the tail (p99) and in the failure counter.
- System pods (CoreDNS, metrics-server) run on the control plane only.
- The QoS application is pinned to `edge-1`; moving it is the job of the MACON agent (v0.4.0).
- The agent image (`agent/Dockerfile`) is not pinned yet; it will be when the MACON agent code is adapted.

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
make apps-up            # QoS app + load-generator script (needs the cluster)
make load-run           # one k6 load ramp, streams the log (~2.5 min)
make agent               # once your code is in ./agent (see section 4)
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

- **In git**: all configs and Grafana dashboards (`grafana/dashboards/*.json`).
- **`./results/<run-id>/`**: experiment output. Keep it, it is the most important data.
- **Docker volumes** (survive `make down`): `prometheus-data`, `ejabberd-db`, `grafana-data`, `agent-data`.
- **Ephemeral**: the OTel collector, the k3d cluster and its pods.

Useful commands:

```bash
make snapshot RUN=exp001   # Prometheus snapshot + git SHA into results/exp001
make backup                # tar.gz of all volumes into ./backups/
```

## 4. Adding your SPADE agent

1. Copy your code into `agent/` and adjust `agent/Dockerfile` and `agent/requirements.txt`.
2. The agent receives these environment variables: `XMPP_SERVER`, `XMPP_DOMAIN`, `OTLP_ENDPOINT`, `RESULTS_DIR`, `KUBECONFIG`.
3. Create its XMPP account by listing it in `XMPP_AGENTS` in `.env` (format `user:password`, space-separated), then run `make bootstrap`.
4. Export a kubeconfig the container can use. Inside Docker the API server address from k3d may not be reachable as-is, so test it:
   ```bash
   k3d kubeconfig get macon > k8s/kubeconfig
   ```
5. `make agent`

For SPADE in this testbed use `await agent.start(auto_register=True)` and `verify_security=False`, because ejabberd runs without TLS.

## 5. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `docker: command not found` in WSL | Enable WSL integration in Docker Desktop (section 1) |
| `Cannot connect to the Docker daemon` | Docker Desktop/daemon is not running |
| `k3d: command not found` | Install k3d (section 1) |
| `port is already allocated` | Another process uses that port; stop it or edit the port mapping in `compose.yaml` |
| No metrics from the cluster in Prometheus | Check `kubectl -n observability logs ds/otel-agent-edge-1`; pods reach the host through `host.k3d.internal:4317` |
| ejabberd unhealthy | `docker compose logs ejabberd`; the XMPP domain in `ejabberd/ejabberd.yml` must match `XMPP_DOMAIN` |

## Security note

The default ejabberd config has no TLS and open in-band registration. It is meant for an isolated test machine, **not** for production or a public network.
