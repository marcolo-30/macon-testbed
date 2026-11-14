# MACON testbed

Reproducible testbed for MACON experiments, split into two planes:

- **Management plane** (docker compose): ejabberd (XMPP) + OpenTelemetry Collector + Prometheus + Grafana + your SPADE agent.
- **Plane under test**: a local Kubernetes cluster (k3d) with `tier=cloud` and `tier=edge` nodes, each running an OpenTelemetry agent that ships metrics to the collector.

```
┌─ MANAGEMENT PLANE (docker compose) ─────┐        ┌─ PLANE UNDER TEST (k3d) ────────┐
│ SPADE agent ←→ XMPP (ejabberd)          │        │ cloud-node        edge-node     │
│ OTel Collector → Prometheus → Grafana   │ ◄───── │ OTel agent        OTel agent    │
│ ./results (experiment output)           │  OTLP  │                                 │
│                                         │ ─────► │                                 │
└─────────────────────────────────────────┘ kube   └─────────────────────────────────┘
                                            config
```

## 1. Prerequisites

You need all of the following **before** running any `make` target.

| Tool | Why | Check |
|---|---|---|
| Docker Engine 24+ (or Docker Desktop) | runs every container, and k3d nodes | `docker version` |
| Docker Compose v2 | `docker compose ...` (not the old `docker-compose`) | `docker compose version` |
| k3d 5.x | local Kubernetes in Docker | `k3d version` |
| kubectl | talk to the cluster | `kubectl version --client` |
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
make cluster-up          # k3d cluster + OTel agent DaemonSet on every node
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
| No metrics from the cluster in Prometheus | Check `kubectl -n observability logs ds/otel-agent`; pods reach the host through `host.k3d.internal:4317` |
| ejabberd unhealthy | `docker compose logs ejabberd`; the XMPP domain in `ejabberd/ejabberd.yml` must match `XMPP_DOMAIN` |

## Security note

The default ejabberd config has no TLS and open in-band registration. It is meant for an isolated test machine, **not** for production or a public network.

## Project status

**Current version:** `v0.2.0` (2026-11-13)

| Tag | Milestone | Status |
|---|---|---|
| `v0.1.0` | Management plane + k3d cluster with edge/fog/cloud workers (Terraform) | Done |
| `v0.2.0` | Per-tier network latency, connected planes, node metrics by tier in Grafana | Done |
| `v0.3.0` | Test application with QoS (measured latency in Grafana) + load generator | Planned |
| `v0.4.0` | Adapted MACON agent + migration actuator | Planned |
| `v1.0.0` | First complete, reproducible experiment (paper release) | Planned |

**What works in v0.2.0**

- Management plane running with Docker Compose.
- Plane under test created with Terraform (`make cluster-up` / `make cluster-down`): 1 control plane and 3 workers (`edge-1`, `fog-1`, `cloud-1`) with different CPU/memory limits (cgroups).
- Per-link network emulation with `tc netem` (edge-fog 10 ms, fog-cloud 40 ms, edge-cloud 50 ms RTT, plus jitter and loss), re-applied on every cluster creation.
- One OpenTelemetry agent per node, shipping node and pod metrics to the management plane.
- Grafana dashboard `Continuum / Nodes` (CPU, CPU as % of the emulated limit, memory, network).

**Node identity**

Nodes are identified by labels, not by container names. Add a node by adding one entry to `workers` in `infra/variables.tf`.

| Kubernetes label | Prometheus label | Meaning | Example |
|---|---|---|---|
| `continuum/name` | `continuum_node` | Logical node name | `edge-1` |
| `continuum/tier` | `continuum_tier` | Continuum level | `edge`, `fog`, `cloud` |
| `continuum/profile` | `continuum_profile` | Hardware class | `rpi`, `gateway`, `vm` |
| `continuum/type` | `continuum_type` | Emulated or real | `sim`, `real` |

**Known limitations**

- The scheduler sees the full host capacity on every node; the real limits are enforced by cgroups.
- All nodes share the same physical CPU, so heterogeneity is in quota, not in speed.
- Link latency is configured and verified with `ping`; it is not measured continuously in Grafana yet.
- System pods (CoreDNS, metrics-server) run on the control plane only.

'''
end = s.index("## 1. Prerequisites")
start = s.find("## Project status")
if start == -1:
    start = end
s = s[:start] + STATUS + s[end:]

def swap(old, new):
    global s
    assert s.count(old) == 1, f"not found exactly once: {old[:60]!r}"
    s = s.replace(old, new)

swap("- **Plane under test**: a local Kubernetes cluster (k3d) with `tier=cloud` and `tier=edge` nodes, each running an OpenTelemetry agent that ships metrics to the collector.",
     "- **Plane under test**: a local Kubernetes cluster (k3d, created with Terraform) with `edge`, `fog` and `cloud` worker nodes. Each node has its own CPU/memory limits and network latency, and runs an OpenTelemetry agent that ships metrics to the collector.")
swap("make cluster-up          # k3d cluster + OTel agent DaemonSet on every node",
     "make cluster-up          # Terraform: k3d cluster (edge/fog/cloud), limits, latency, OTel agents")
swap("| make, git, curl | automation and scripts | `make --version` |",
     "| Terraform 1.5+ | creates the plane under test | `terraform version` |\n| make, git, curl | automation and scripts | `make --version` |")
swap("`kubectl -n observability logs ds/otel-agent`",
     "`kubectl -n observability logs ds/otel-agent-edge-1`")

# ---- Architecture diagram
L = [
    "┌─ MANAGEMENT PLANE (docker compose) ─────┐",
    "│ SPADE agent ←→ XMPP (ejabberd)          │",
    "│ OTel Collector → Prometheus → Grafana   │",
    "│ ./results (experiment output)           │",
    "│                                         │",
    "└─────────────────────────────────────────┘",
]
W = 40
R = [
    "┌─ PLANE UNDER TEST (k3d + Terraform) ──┐",
    "│" + " edge-1      fog-1       cloud-1".ljust(W) + "│",
    "│" + " OTel agent  OTel agent  OTel agent".ljust(W) + "│",
    "│" + " (netem latency between nodes)".ljust(W) + "│",
    "│" + "".ljust(W) + "│",
    "└" + "─" * W + "┘",
]
mid = ["        ", " ◄───── ", "  OTLP  ", " ─────► ", " kube   ", "        "]
mid = ["        ", " ◄───── ", "  OTLP  ", "        ", " ─────► ", " kube   "]
diagram = "\n".join(L[i] + mid[i] + R[i] for i in range(6)) + "\n" + " " * 44 + "config\n"
a = s.index("┌─ MANAGEMENT PLANE")
b = s.index("```", a)
s = s[:a] + diagram + s[b:]
