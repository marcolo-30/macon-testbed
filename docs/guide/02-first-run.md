# 2. First run: bring the testbed up and run your first experiment

This page assumes you finished [01-install.md](01-install.md): Docker, k3d, kubectl,
make, git, curl and Python 3 with PyYAML are installed, and `make preflight`
says `All good.`

Run every command from the repository folder (for example `~/macon-testbed`).

At the end of this page you will have:

- the whole testbed running on your PC,
- looked at it in Grafana,
- run one small experiment with and without MACON agents,
- read its report,
- stopped everything cleanly.

Plan about **1 hour**: about 10 min to create everything, 5 min to verify it,
25 min for the experiment, plus reading.

---

## A few words first

You will meet these terms all the time. Each one is short here; the page explains more
when it is used.

| Term | What it means here |
|---|---|
| **Container** | A small, isolated program package run by Docker. Every service of the testbed is a container. |
| **Docker Compose** | A tool that starts several containers from one file (`compose.yaml`). |
| **Kubernetes** | A system that runs containers on a group of machines (a *cluster*) and decides where each one runs. |
| **k3d** | Runs a small Kubernetes cluster *inside* Docker containers on your PC. Each "machine" (node) is a container. |
| **Node** | One machine of the cluster. Here they are emulated: `edge-1`, `fog-1`, `cloud-1`, ... |
| **Pod** | The unit Kubernetes runs: one or a few containers together, on one node. |
| **Infra backend** | The Python code in `macon/infra/` that creates the cluster. The `k3d` backend (used here) drives k3d, docker and kubectl to build the emulated continuum on your PC. |
| **Edge / fog / cloud** | Three levels of computers: small devices near the user (edge, 1 CPU), local gateways (fog, 2 CPUs), a data centre (cloud, 4 CPUs). |
| **Latency, RTT** | The delay of the network. RTT (round-trip time) = time to go to the other node and back, in milliseconds (ms). |
| **QoS** | Quality of service: here a number from 0 to 1, the share of requests that were answered fast enough. 1 = perfect. |
| **SLO** | Service level objective: the time limit for "fast enough" (300 ms in our example). |
| **MACON agent** | A program that watches an application and **moves (migrates)** its parts to another node when the QoS drops. |
| **SPADE, XMPP** | SPADE is the Python framework the agents are written with. Agents talk to each other through XMPP (a chat protocol); the XMPP server is ejabberd. |
| **Migration** | Moving one component of an app to another node. The old pod is stopped and a new one starts on the target node. |
| **Scenario** | One YAML file in `scenarios/` that describes an experiment: nodes, apps, load, agents, what to compare. |
| **Arm** | One variant being compared, for example `none` (no agents) and `reactive` (agents on). |
| **Seed** | A number that fixes the random load pattern. Same seed = same load, so arms are compared fairly. |
| **Prometheus** | A database of measurements over time (metrics). |
| **Grafana** | A web page that draws charts from Prometheus. |
| **OpenTelemetry (OTel)** | The standard the apps and nodes use to send their metrics to Prometheus. |

---

## Step 1. Bring everything up

### 1.1 Create your settings files

The testbed reads two small files that are **not** in git:

- `.env`: passwords for Grafana and the XMPP server.
- `local.mk`: the size of the cluster (how many fog, edge and cloud nodes).

```bash
cp .env.example .env
nano .env        # replace every "change-me" with your own password, then Ctrl+O, Enter, Ctrl+X
```

Remember the values of `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD`: you log in to
Grafana with them.

Now set the cluster size used in this guide: 2 fog nodes, 2 edge nodes under each fog,
and 1 cloud node (7 nodes in total, called *workers*). Without `local.mk` the default is
only 3 workers, which is too small for the example experiment.

```bash
cat > local.mk <<'EOF'
FOG := 2
EDGE_PER_FOG := 2
CLOUD := 1
RAM_BUDGET_MB := 13000
EOF
make
```

`RAM_BUDGET_MB` is a safety limit: the memory ceilings of the 7 workers add up to
12 288 MB, so it must be at least that. These are ceilings, not real use: at rest the
whole stack uses about 3.5 GiB.

**What you should see:** `make` prints the list of commands and ends with
`Topology: FOG=2 EDGE_PER_FOG=2 CLOUD=1 (override on the command line or in local.mk)`.

> **If it fails**
> - `make` still says `FOG=1 EDGE_PER_FOG=1`: `local.mk` is not in the repository root,
>   or a line has a typo. Check with `cat local.mk`.
> - Every later `make` command reads `local.mk`. If you ever change the node counts
>   in it, the next `make cluster-up` or `make stack-up` **recreates** the cluster
>   (`make cluster-plan` shows it first, without changing anything).

### 1.2 Create the three layers: `make stack-up`

The testbed has three layers. `make stack-up` creates them in this order:

1. **Management plane** (`make up`): containers started with Docker Compose. They are the
   "control room", outside the emulated continuum: ejabberd (XMPP server for the agents),
   the OpenTelemetry Collector (receives metrics), Prometheus (stores them), Grafana
   (draws them), Loki and Alloy (store the agents' event logs). It also creates the XMPP
   accounts (`make bootstrap`).
2. **Cluster, the plane under test** (`make cluster-up`): the `k3d` infra backend (Python) creates a k3d cluster
   called `continuum` with the 7 workers. Each worker gets a CPU and memory limit
   (edge 1 CPU / 1 GB, fog 2 CPUs / 2 GB, cloud 4 CPUs / 4 GB) and a delay on every network
   link (with `tc netem`, a Linux tool that adds delay, jitter and packet loss). It also
   starts, on every node, an OTel agent (sends the node's metrics) and `netprobe` (measures
   the latency to every other node).
3. **Apps** (`make apps-up`): a small test application (`qos-app`) on `edge-1`. `make
   verify` uses it to check that application metrics arrive.

```bash
make stack-up
```

It takes about **8-10 minutes** with 7 workers (the first time a bit longer, because
Docker downloads the images). You will see a lot of output scrolling by. That is normal.
The cluster step first lists what it will do, one line per change starting with `  - `
(on a fresh PC: `  - create cluster continuum: 1 server + 7 workers ...`), then prints one
`--- ...` line per step (`--- k3d cluster create continuum (7 workers)`,
`--- worker limits and labels`, `--- netem on 7 nodes`, ...).

**What you should see:** the cluster step ends with
`cluster continuum: up to date (kubeconfig ...)`, and at the end `make stack-up` runs
`make status` for you (next step).

> **If it fails**
> - `make preflight` fails at the start: a tool is missing or Docker is not running. Go
>   back to [01-install.md](01-install.md).
> - `Bind for 0.0.0.0:3000 failed: port is already allocated` (or 9090, 5222, 5280, 4317,
>   4318): another program uses that port. Stop it and run `make stack-up` again.
> - `invalid scenario: topology: worker memory ceilings add up to ... MB, above
>   ram_budget_mb`: `RAM_BUDGET_MB` in `local.mk` is too small (see 1.1).
> - It stops halfway: run `make stack-up` again. Each step only does what is missing.
> - On Windows, keep the repository inside WSL (`~/...`), not under `/mnt/c/...`.

### 1.3 Look at the state: `make status`

```bash
make status
```

**What you should see:** three blocks.

```
--- management plane
NAME                      STATUS
macon-ejabberd-1          Up 3 minutes (healthy)
macon-grafana-1           Up 3 minutes
macon-prometheus-1        Up 3 minutes
...
prometheus: Prometheus Server is Ready.
--- plane under test
NAME                       STATUS   ROLES                  AGE   VERSION        NAME
k3d-continuum-agent-0      Ready    <none>                 5m    v1.35.5+k3s1   edge-1
...
k3d-continuum-server-0     Ready    control-plane,master   5m    v1.35.5+k3s1
NAME                          READY   STATUS    RESTARTS   AGE
netprobe-...                  1/1     Running   0          4m
otel-agent-edge-1-...         1/1     Running   0          4m
...
--- applications
NAME                       READY   STATUS    RESTARTS   AGE
qos-app-...                1/1     Running   0          2m
```

The last column of the nodes list is the **logical name** (`edge-1`, `fog-1`, ...).
That is the name used everywhere else. The container names (`k3d-continuum-agent-0`)
do not matter. `k3d-continuum-server-0` is the control plane: the node where Kubernetes
itself runs. Applications never run there.

> **If it fails**
> - `no cluster`: the cluster layer is missing. Run `make cluster-up`.
> - `no applications`: run `make apps-up`.
> - A node is `NotReady`: wait one minute and run `make status` again.

### 1.4 Check everything: `make verify`

`make verify` is the testbed's self-test. It checks the three layers and measures the
real latency of every link.

```bash
make verify
```

It takes about **3-5 minutes**: some checks wait up to 2 minutes for metrics, and it
waits 60 s so the latency probe can collect samples.

**What you should see:** one line per check, starting with `PASS` or `FAIL`, grouped
like this:

```
Topology: 2 fog, 2 edge per fog (4 edge), 1 cloud = 7 workers, 42 directed links
== management plane
PASS  Prometheus ready
PASS  Grafana healthy
PASS  ejabberd healthy
== plane under test
PASS  all nodes Ready
PASS  edge nodes (got 4, expected 4)
...
PASS  edge-1 hangs from fog-1 (got fog-1)
PASS  limits on k3d-continuum-agent-0 (edge-1, edge): 1000000000 1073741824 (expected 1000000000 1073741824)
...
PASS  netem rules on k3d-continuum-agent-0 (got 6, expected 6)
== applications
PASS  qos-app Running
PASS  qos-app runs on edge-1 (node k3d-continuum-agent-0)
== metrics (each check waits up to 2 minutes)
PASS  node metrics per logical node (got 7, expected 7)
PASS  network probe links (got 42, expected 42)
PASS  QoS app metrics labelled edge-1 (got 1, expected 1)
== link latency vs design (median, tolerance max(6 ms, 25%))
ok   cloud-1 -> edge-1        median   50.4   design 50
ok   edge-1 -> edge-2         median   20.2   design 20
...
PASS  all 42 links within tolerance of the design (out of tolerance: 0)

RESULT: 35 passed, 0 failed
```

How to read it:

- With 7 workers there are **35 checks**. You want `RESULT: 35 passed, 0 failed`.
- The limits line shows the CPU in nano-CPUs and the memory in bytes:
  `1000000000 1073741824` = 1 CPU and 1 GiB (an edge node).
- `netem rules ... expected 6`: each node has one delay rule towards each of the 6 other
  nodes.
- **The latency table** has one line per *directed* link (7 x 6 = 42). `median` is the
  measured value in ms; `design` is the value the testbed is meant to emulate. The
  design values are assumptions, not measurements of real networks:

  | Link | Design RTT |
  |---|---|
  | edge and its own fog | 10 ms |
  | two edges under the same fog | 20 ms |
  | edge and the fog of another group | 30 ms |
  | two edges under different fogs | 40 ms |
  | fog and fog | 20 ms |
  | fog and cloud | 40 ms |
  | edge and cloud | 50 ms |

- **Tolerance**: a link is `ok` if the median is within **6 ms or 25 % of the design
  value, whichever is larger**. For a 10 ms link anything from 4 to 16 ms is fine; for a
  50 ms link, 37.5 to 62.5 ms. A line marked `OUT` is outside.
- The median is used because a lost packet costs about 1 s and would spoil an average.

> **If it fails**
> - `FAIL  netem rules ...` or many `OUT` lines with a median near 0: the delay rules are
>   gone (this happens after Docker or the PC restarts). Run `make netem-reapply`, then
>   `make verify` again (see Step 5).
> - `FAIL  edge nodes (got 1, expected 4)` and similar: `make verify` and the cluster
>   disagree on the size. Both read `local.mk`; check that it was there when you ran
>   `make stack-up`.
> - `FAIL  network probe links (got 30, expected 42)`: the probes are still starting. Wait
>   a minute and run `make verify` again.
> - A few `OUT` lines with values a bit above the design: your PC is busy (another heavy
>   program). Close it and run again.
> - `FAIL  Grafana healthy` or `ejabberd healthy`: run `make up` again and look at
>   `docker compose ps`.

---

## Step 2. Open the tools

All three tools run in the management plane. Open them in the browser of your PC (on
Windows, the normal Windows browser works with WSL).

| Tool | Address | Login |
|---|---|---|
| Grafana (charts) | http://localhost:3000 | `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` from `.env` |
| Prometheus (raw metrics) | http://localhost:9090 | none |
| ejabberd admin (XMPP server) | http://localhost:5280/admin | `admin@macon.local` (that is `XMPP_ADMIN_USER@XMPP_DOMAIN`) / `XMPP_ADMIN_PASS` from `.env` |

**What you should see:**

- **Prometheus**: a search box. Type `k8s_node_cpu_utilization_ratio` and press
  *Execute*: one line per node, with the CPU cores it uses right now (despite the name,
  it is cores, not a fraction). Try also `netprobe_rtt_seconds_count`.
- **ejabberd**: a web admin page. Under *Virtual Hosts > macon.local > Users* you see the
  accounts. The agents of a scenario get their own accounts (`agent_d1`, ...) when they
  are deployed.
- **Grafana**: after logging in, open *Dashboards*, folder **MACON**. Every dashboard is
  stored as a file in `management/grafana/dashboards/`, so it comes back the same after
  a reinstall.

> **If it fails**
> - Grafana rejects your password: Grafana only reads the password from `.env` the
>   **first** time it starts (then it is kept in its volume). If you changed `.env`
>   later, log in with the old password, or wipe Grafana's data with `make stack-nuke`
>   (this deletes all data, see Step 5).
> - The page does not load: check `make status`; the container must be `Up`.

### Tour of the dashboards

Each dashboard has a time range at the top right (for example *Last 15 minutes*) and a
refresh button. Most panels only show something while there is load or a run.

**Continuum / Scenario run** (the main one for experiments)

At the top: *App* (which application) and *Run* (which experiment run, for the tables).

| Panel | The question it answers |
|---|---|
| Mean QoS | On average, how good was the service in the time range? (0-1) |
| Time with QoS < 0.8 | How many seconds was the service degraded? |
| Time with QoS >= 0.9 / >= 0.5 | How many seconds was it very good / at least acceptable? |
| Migrations | How many times did a component move? |
| Worst p95 latency | The slowest moment: 95 % of requests were faster than this. |
| Application QoS (0-1; SLO met) | QoS over time. The dashed line is the level where the agent may act. |
| End-to-end latency p95 | How long requests take, over time. |
| Where each component runs | One row per component, coloured by node. Coloured = can migrate, grey = fixed. A colour change is a migration. |
| Load: requests arriving vs answered per second | How much load arrives and how much the app answers. When *arriving* is above *answered*, requests pile up: the node is saturated and QoS falls. Vertical marks = moves. |
| Requests answered per second | Answers by result (`ok` / `error`). Errors appear while a component restarts. |
| Node CPU, % of its capacity | 100 % = the node used its whole CPU quota (saturated). |
| Migrations: what moved, from where to where, and why | One row per move (filled in **after** the run is collected). |
| Messages between agents | The negotiation between agents, message by message (after collection). |
| The same story in sentences | Each agent event as a plain sentence, like "Agent d1 finished moving back to fog-1 (fog) in 34 s" (after collection). |

**Continuum / MAS (multi-agent)**

Focus on the agents talking to each other (MAS = multi-agent system). Pick a *Run*.
When an agent needs a node outside its own domain, it **requests** one; the other agents
**offer** one or **refuse**; the requester **accepts** the best offer, moves the component
and **confirms**; when the component leaves, the node is **freed**. This exchange is
called *Contract Net*. Panels: migrations and their reasons, the messages, how many
messages by type, how many negotiations, QoS, node CPU, where each component runs, and
the story in sentences. (Some panel texts still mention "hospitals": the v0.6 setup
used hospital sites as domains.)

**Continuum / Nodes**

The emulated machines. *CPU used (cores)*, *CPU % of emulated limit* (100 % = the node's
quota is used up), *Memory working set* (memory in use) and *Network I/O* (traffic),
one line per node.

**Continuum / Network**

The links between nodes, measured by `netprobe` every 2 s. *Median RTT* is the latency
of each link (compare with the design table above). *p99 RTT* and *mean RTT* show the
spikes caused by lost packets. *Failed probes* counts probes that got no answer.

**Continuum / QoS app**

The small `qos-app` from `make apps-up` (the v0.3-v0.4 setup): p95 and mean latency,
throughput, node CPU, the active agent policy, migrations and where the app runs. It
stays mostly empty unless you send it load with `make load-run`.

**Continuum / onco-pipeline**

The oncology imaging pipeline of v0.5 (a different demo application). It stays empty
unless that application runs. You can skip it for now.

---

## Step 3. Your first experiment: `byoa-hello`

The scenario `scenarios/byoa-hello.yaml` is small:

- **App** `hello` with two components: `front` (receives the requests) and `back` (does
  the work, about 30 ms of CPU per request). Only `back` can migrate. It starts on
  `edge-1`, a 1-CPU node.
- **Load**: the profile `ramp-burst` with seed 1. It sends requests with k6 (a load
  testing tool), in three bursts that grow to about 30 requests per second, a bit more
  than one edge core can serve. About 10.5 minutes.
- **QoS**: the share of requests answered within 300 ms.
- **Domains**: `d1` = `fog-1`, `edge-1`, `edge-2`; `d2` = `fog-2`, `edge-3`, `edge-4`.
  Each domain gets one agent; the cloud gets a monitor-only agent that can offer
  `cloud-1`.
- **Arms**: `none` (no agents: the app stays on `edge-1` and suffers) and `reactive`
  (agents on: they move `back` when the QoS drops).
- **Seeds**: just `1`.

### 3.1 Check the scenario file: `validate`

```bash
python3 -m macon validate scenarios/byoa-hello.yaml
```

**What you should see:**

```
byoa-hello: valid
```

This only reads the file. A typo prints `invalid scenario: ...` and exits with code 2.

### 3.2 Preview the topology: `topology`

```bash
python3 -m macon topology scenarios/byoa-hello.yaml
```

This applies nothing. **What you should see** (shortened):

```
nodes: 7 workers (default tier profiles; * = own values; k3d container in brackets)
  edge-1    edge   rpi        1 cpu  1024 MB  parent fog-1  domain d1  [agent-0]
  edge-2    edge   rpi        1 cpu  1024 MB  parent fog-1  domain d1  [agent-1]
  ...
  cloud-1   cloud  vm         4 cpu  4096 MB                           [agent-6]

domains (one agent each):
  d1: fogs fog-1; nodes fog-1, edge-1, edge-2
  d2: fogs fog-2; nodes fog-2, edge-3, edge-4
clouds: cloud-1 (one monitor-only agent each)

links: 21 (default design values; RTT split in half per direction)
    edge-1 <-> edge-2   edge-edge-same     20 ms  jitter 2 ms  loss 0.5%  100 Mbit/s
    ...
RAM ceilings: 12288 / 13000 MB budget

apps:
  hello (container) domain d1, namespace app-hello, qos simple, load ramp-burst x1.0
agents: policy reactive params {}
runs: arms ['none', 'reactive'] x seeds [1]

infra: backend k3d, k3d cluster continuum (`macon infra plan` previews the changes)
make: FOG=2 EDGE_PER_FOG=2 CLOUD=1 RAM_BUDGET_MB=13000
```

"Default" means the design values in `macon/infra/defaults.py`. The last line must match
your `local.mk`. Then the scenario uses the cluster you
already have and nothing is recreated.

### 3.3 Deploy the app: `up --arm none`

```bash
python3 -m macon up scenarios/byoa-hello.yaml --arm none
```

`macon up` does three things:

1. **Cluster**: compares the live cluster with the scenario. If they match, it leaves it
   alone. If they differ, it lists the changes and stops, asking you to add `--yes`
   (with a different number of nodes that would recreate the cluster; you do not want
   it now).
2. **Apps**: builds the `hello` image, loads it into the cluster and starts `front` and
   `back` in the namespace `app-hello` (a *namespace* is a named folder for Kubernetes
   objects).
3. **Agents**: with `--arm none`, no agents. `macon run` starts the agents of each arm
   itself, so you do not need them now.

The first time takes a few minutes (image build).

**What you should see:**

```
--- cluster
    the live cluster matches the scenario: no change
--- apps
  hello (container) -> namespace app-hello, domain d1
    build
...
--- agents (arm none)
    arm none: no agents
```

> **If it fails**
> - `the cluster differs from the scenario` and `re-run with --yes`: your cluster
>   does not have the 2/2/1 layout (the lines below that message say what differs). Check `local.mk` (Step 1.1). Do not add `--yes`
>   unless you want to recreate the cluster (8-10 min).
> - `Docker network macon_default not found`: the management plane is down. Run `make up`.
> - `cluster not reachable`: run `make status`; if there is no cluster, `make cluster-up`.
> - `python3 -m macon up scenarios/byoa-hello.yaml --dry-run` prints what it would do
>   without changing anything.

### 3.4 Run the experiment: `run`

```bash
python3 -m macon run scenarios/byoa-hello.yaml
```

This takes about **25 minutes** (2 runs of about 13 minutes each). Leave the terminal
open. Make sure your PC does not go to sleep (see Step 5).

What happens, for each arm x seed (here: `none` then `reactive`, seed 1):

1. **Clean start**: it deletes any agents left over, and **resets** the app: re-applies
   its files (this undoes any migration, so `back` is on `edge-1` again) and restarts its
   pods.
2. **Settle**: waits 30 s (`--settle-s`) so the app is idle.
3. **Agents**: starts the agents of this arm as pods in the namespace `macon-agents`:
   `agent-d1`, `agent-d2` and `agent-cloud-1`. Arm `none` starts none.
4. **Load**: starts the k6 Job (a *Job* is a pod that runs once until it finishes)
   and waits for it to end.
5. **Recovery**: waits 60 s more (`--post-s`) to see how the app recovers.
6. **Collect**: saves the load log and the agents' logs and events into
   `results/<run-id>/`.
7. **Clean up**: deletes the agents.

**Arm order**: with several seeds, the order rotates by one step per seed (seed 1:
`none, reactive`; seed 2: `reactive, none`; ...), so no arm always runs first.

**What you should see** (shortened):

```
=== byoa-hello: 2 run(s) = arms ['none', 'reactive'] x seeds [1]

=== [1/2] byoa-hello-none-s1
--- agents down
--- reset apps
    settling 30s
--- agents (arm none)
    arm none: no agents
--- load
    waiting for 1 load job(s) (timeout 1546s)
    jobs: {'app-hello/k6-load': 'complete'}; recovery 60s
--- collect
--- agents down
=== byoa-hello-none-s1: ok -> .../results/byoa-hello-none-s1

=== [2/2] byoa-hello-reactive-s1
...
=== byoa-hello-reactive-s1: ok -> .../results/byoa-hello-reactive-s1
```

> **If it fails**
> - `results already exist`: `macon run` never overwrites results. Move the old folders
>   away (for example `mv results/byoa-hello-none-s1 results/old-none-s1`) and run again.
> - `uncommitted changes: commit them, or --allow-dirty`: you edited a file in the
>   repository. Results must be traceable to a git version, so commit first. For a quick
>   test only, add `--allow-dirty` (the manifest records it).
> - `the live cluster differs from the scenario (macon up first)`: see 3.3.
> - `[WARN] testbed stalled ... s during the load`: your PC slept or froze. The run is
>   kept but `macon report` will drop it. Run that seed again (move its folders away
>   first).
> - You pressed Ctrl+C: the agents are deleted; the run's `manifest.json` says
>   `aborted: ...`. Move the folder away and start again.

### 3.5 Watch it live in Grafana

While `macon run` works, open **Continuum / Scenario run**:

1. Time range: **Last 30 minutes** (or *Last 15 minutes* during one run). The refresh is
   every 10 s.
2. *App*: `hello`.
3. *Run*: leave it on *All* for now. The run list and the three tables at the bottom
   (migrations, messages, sentences) only fill in **after** a run is collected, because
   the agents' events are read from `results/`.

What to look for:

- In arm `none`, at each burst the *Load* panel shows *arriving* above *answered*,
  `edge-1` reaches 100 % in *Node CPU*, and *Application QoS* falls towards 0. It
  recovers only when the burst ends.
- In arm `reactive`, the QoS starts to fall, then a vertical mark appears and *Where each
  component runs* changes colour: `back` moved (for example to `fog-1`). The QoS goes back
  up. In the quiet periods `back` may return home to `edge-1`.

To look at one finished run later, set the time range to that run. The exact times are
in its `manifest.json` (`load_start` and `end`, see Step 4). Pick it in *Run* too.

### 3.6 Check the QoS contract during the load: `validate --live`

Every app must publish a few standard metrics (the *QoS contract*), otherwise the agents
are blind. `--live` asks Prometheus whether they are there. Run it **in a second
terminal, while the load is running** (the counters only exist once requests arrive):

```bash
python3 -m macon validate scenarios/byoa-hello.yaml --live
```

**What you should see:**

```
byoa-hello: valid
== hello (container, domain d1)
  PASS  app_qos: 0.950 on edge-1
  PASS  app_arrivals_total: 1834 in 120 s
  PASS  app_stage_duration_seconds: 2 components
contract OK
```

(The numbers depend on the moment.) `app_qos` is the QoS gauge; `app_arrivals_total`
counts arriving requests; `app_stage_duration_seconds` is the time spent in each
component.

> **If it fails**
> - `WARN ... no series ... check during or right after a load`: no requests in the last
>   120 s. Run it during the load, or look further back with `--window-s 600`.
> - `FAIL  Prometheus at http://localhost:9090 not reachable`: the management plane is
>   down (`make status`).

### 3.7 Write the report: `report`

When `macon run` has finished:

```bash
python3 -m macon report scenarios/byoa-hello.yaml
```

It reads the runs from `results/`, asks Prometheus for the numbers of each run window
and prints the summary. **What you should see:** the tables explained in Step 4, then

```
--- .../results/byoa-hello-report/summary.md, runs.csv, runs.json
```

The report needs the Prometheus data of the runs (kept for 90 days). Run it before you
delete the volumes (Step 5).

---

## Step 4. Understand the results

### 4.1 One folder per run

Each run writes `results/<scenario>-<arm>-s<seed>/`, here
`results/byoa-hello-none-s1/` and `results/byoa-hello-reactive-s1/`. The `results/`
folder is not in git: it is your most important data, keep it.

| File | What it is |
|---|---|
| `manifest.json` | The run's identity card (below). |
| `scenario.yaml` | A copy of the scenario file as it was. |
| `scenario.json` | The scenario with every default filled in (what the tools really used). |
| `apps/hello/app.conf`, `metrics.conf` | What the agents were told about the app: its components, which can migrate, and the Prometheus queries they read. |
| `agents.yaml` | The Kubernetes objects of the agents (no passwords: secrets are never saved). Empty for arm `none`. |
| `load.yaml` | The k6 load Job and its schedule. |
| `load-k6-load.log` | The output of k6. The last line, `K6_SUMMARY {...}`, has the totals: `http_reqs` (requests sent), `http_req_failed` (share of failed requests), `http_req_duration` (latency, in ms). |
| `agent-d1/`, `agent-d2/`, `agent-cloud-1/` | Only for arms with agents: `agent.log` (full log of the agent pod) and `events.jsonl` (its events). |

**`manifest.json`** (real example, shortened):

```json
{
 "run_id": "byoa-hello-reactive-s1",
 "scenario": "byoa-hello",
 "arm": "reactive",
 "seed": 1,
 "policy": "reactive",
 "params": {},
 "git": {"sha": "7210668...", "dirty": false},
 "status": "ok",
 "times": {
  "start":        {"utc": "2026-12-12T20:31:27Z", "epoch": 1797107487.867},
  "agents_ready": {"utc": "2026-12-12T20:32:12Z", ...},
  "load_start":   {"utc": "2026-12-12T20:32:12Z", ...},
  "load_end":     {"utc": "2026-12-12T20:43:14Z", ...},
  "end":          {"utc": "2026-12-12T20:44:32Z", ...}
 },
 "jobs": {"app-hello/k6-load": "complete"},
 "health": {"ok": true, "stall_s": 0, "stalls": [], "signal": "sum(rate(netprobe_rtt_seconds_count[30s]))"}
}
```

| Field | Meaning |
|---|---|
| `run_id`, `scenario`, `arm`, `seed` | Which run this is. |
| `policy`, `params` | The agents' decision rule and its settings (`none` for arm `none`). |
| `git.sha`, `git.dirty` | The exact code version. `dirty: true` means there were uncommitted changes (`--allow-dirty`). |
| `status` | `ok`, `load-failed` (the load Job did not complete) or `aborted: ...`. Only `ok` runs go into the report. |
| `times` | When each phase started, in UTC and as a Unix time (`epoch`, seconds). The report window goes from `load_start` to `end`. Use these times as the Grafana time range. |
| `jobs` | The final state of each load Job. |
| `health.ok`, `health.stall_s`, `health.stalls` | Did the testbed **stall** during the load? If the PC sleeps or the WSL/Docker VM freezes, every node stops, but Prometheus keeps showing old values as if nothing happened. So the tool looks at the probes' sample rate (`signal`): a stretch of at least 30 s where it falls below a quarter of normal is a stall. `stall_s` is the total seconds, `stalls` the [start, end] times. A run with a stall is not valid. |

**`agent-<x>/events.jsonl`** has one JSON line per thing the agent did. Every line has
`t` (time, UTC), `run_id` and `kind`. The most useful kinds:

| kind | Meaning |
|---|---|
| `agent_started` | The agent started; lists the components it manages. |
| `policy_changed`, `metrics_changed` | It read its policy and metric queries. |
| `migration_planned` | It decided to move a component: `component`, `origin`, `target`, `reason`, `via` (`local` = inside its domain, `contract-net` = a node lent by another agent). |
| `migration_done` / `migration_failed` | The move finished: `ready_s` (seconds until the new pod served) and `seconds` (until the old pod was gone too). |
| `migration_skipped` | It wanted to move but found no valid target. |
| `cnp_*` | Contract Net messages with the other agents. |
| `agent_stopped` | The agent was stopped at the end of the run. |

A real line (shortened):

```json
{"t": "2026-12-12T20:34:49.968+00:00", "run_id": "byoa-hello-reactive-s1", "kind": "migration_done",
 "component": "back", "origin": "edge-1", "target": "fog-1", "ready_s": 4.2, "seconds": 34.0,
 "app": "hello", "via": "local", "text": "Agent d1 finished moving back to fog-1 (fog) in 34 s"}
```

The `text` field is the sentence Grafana shows in *The same story in sentences*.
To see only the moves:

```bash
grep migration_done results/byoa-hello-reactive-s1/agent-*/events.jsonl
```

### 4.2 The report: `results/byoa-hello-report/summary.md`

`macon report` writes `summary.md` (for reading), `runs.csv` (one row per run, for a
spreadsheet) and `runs.json` (everything, for scripts). A real `summary.md` of this
scenario:

```
# byoa-hello: 2 runs

Median per arm (range over seeds). QoS time columns in seconds.

| Arm | n | qos_mean | t_qos_ge_0_9 | t_qos_ge_0_5 | t_qos_lt_0_8 | qos_min | p95_max_s | migrations | pause_s | cost_units |
|---|---|---|---|---|---|---|---|---|---|---|
| none | 1 | 0.644 [0.644, 0.644] | 385 [385, 385] | 445 [445, 445] | 310 [310, 310] | 0.000 [0.000, 0.000] | 30 [30, 30] | 0 [0, 0] | 0 [0, 0] | 409 [409, 409] |
| reactive | 1 | 0.963 [0.963, 0.963] | 695 [695, 695] | 720 [720, 720] | 40 [40, 40] | 0.372 [0.372, 0.372] | 4.730 [4.730, 4.730] | 1 [1, 1] | 34 [34, 34] | 748 [748, 748] |
```

Your numbers will be a bit different: the runs are real and your PC is not mine.

**First table: one row per arm.** Each cell is the **median over the seeds**, with the
**[smallest, largest]** value in brackets. With one seed, all three are the same number.
`n` = number of seeds. Everything is measured from the start of the load to the end of
the run, sampled every 5 s.

| Column | Meaning | Better when |
|---|---|---|
| `qos_mean` | Average QoS (0-1). 0.963 = on average 96 % of requests met the 300 ms SLO. | higher |
| `t_qos_ge_0_9` | Seconds with QoS of 0.9 or more (very good). | higher |
| `t_qos_ge_0_5` | Seconds with QoS of 0.5 or more (at least acceptable). | higher |
| `t_qos_lt_0_8` | Seconds with QoS **below 0.8**: the time the service was degraded. Often the most telling number. | lower |
| `qos_min` | The worst moment's QoS. | higher |
| `p95_max_s` | The worst p95 latency, in seconds: at the worst moment, 95 % of requests were faster than this. 30 is the top of the latency scale: requests took 30 s or more. | lower |
| `migrations` | Number of moves done by the agents (counted from `migration_done` events). | fewer, for the same QoS |
| `pause_s` | Total seconds the moves took (sum of `seconds` of each `migration_done`). | lower |
| `cost_units` | Resource cost: CPU core-seconds the app used on each tier, multiplied by a price (edge 1, fog 2, cloud 4). Moving to bigger nodes costs more. | lower |

So here: without agents the service was degraded for 310 s; with the reactive agents
only 40 s, at the price of 1 migration (34 s) and a higher cost (748 vs 409).

**Second table: the paired comparison.**

```
Paired by seed (b - a; exact Wilcoxon, two-sided).

| a | b | metric | n | median a | median b | median b - a | b better in | p |
|---|---|---|---|---|---|---|---|---|
| none | reactive | qos_mean | 1 | 0.644 | 0.963 | 0.319 | 1/1 | 1.0 |
| none | reactive | t_qos_lt_0_8 | 1 | 310 | 40 | -270 | 1/1 | 1.0 |
...
```

- For every pair of arms (`a`, `b`) and a few metrics, it takes the seeds both arms have
  and compares them **seed by seed** ("paired"): same seed = same load, so the difference
  comes from the arm, not from the load.
- `median b - a`: the typical difference. Negative for `t_qos_lt_0_8` is good (less
  degraded time).
- `b better in 1/1`: in 1 of the 1 seeds, arm `b` was better than `a` on this metric
  ("better" means higher or lower depending on the metric, see the table above).
  `0/1` for `migrations` and `cost_units` only means `b` used more of them.
- `p`: the result of the **exact Wilcoxon signed-rank test**, a standard test for paired
  data. It answers: "if both arms were really equal, how likely would a difference this
  consistent be by chance?" Small `p` (commonly below 0.05) = the difference is unlikely
  to be luck.

**Why one seed is not a statistical result.** With 1 seed, `p` is always `1.0`: one
comparison cannot tell a real effect from luck. The smallest `p` possible with `n`
seeds is 2 / 2^n: 0.5 with 2 seeds, 0.0625 with 5, 0.031 with 6, 0.0039 with 9. So you
need **at least 6 seeds** to reach p < 0.05, and about 10 for a solid result. This first
run checks that the mechanism works; it does not prove anything. Look at
`docs/results/ub-4arms/summary.md` for a real comparison (9 seeds per arm, `p = 0.0039`).

To use more seeds, write them in the scenario (for example `seeds: [1, 2, 3, 4, 5, 6]`;
how to edit scenarios is the topic of the next page). Each extra seed adds about 25 min
here.

**Dropped seeds.** If a run had a stall (`health.ok` false), `macon report` drops that
seed **from every arm**, so the comparison stays fair, and says so at the top of
`summary.md`:

```
Testbed stalled 295 s during ub-4arms-reactive-s12 (host sleep or freeze): seed 12 dropped from every arm.
```

`--keep-stalled` keeps it anyway (not recommended).

---

## Step 5. Stop and clean up

### 5.1 Remove the scenario: `macon down`

```bash
python3 -m macon down scenarios/byoa-hello.yaml
```

Removes the scenario's agents and its app (namespace `app-hello`). The cluster and the
management plane keep running, ready for another scenario.

**What you should see:** `--- agents down` and `--- apps`.

(`--cluster --yes` would also destroy the cluster. Use `make stack-down` instead, below.)

### 5.2 Stop everything, keep the data: `make stack-down`

```bash
make stack-down
```

Stops any load, destroys the cluster and stops the management plane, in reverse order.
The Docker **volumes** stay: Prometheus history, Grafana settings and XMPP accounts.
Your `results/` folder is never touched. Next time, `make stack-up` brings it all back,
and `macon report` still works on old runs.

### 5.3 Delete everything: `make stack-nuke`

```bash
make stack-nuke
```

It asks `This deletes the cluster AND the volumes (metrics, XMPP users). Type 'yes':`
and only goes on if you type `yes`. You lose the Prometheus history: `macon report` can
no longer compute the numbers of old runs. Keep a copy first (next section). `results/`
is not deleted.

### 5.4 Keep a copy of the data

```bash
make snapshot RUN=byoa-hello-first     # Prometheus snapshot + git SHA -> results/byoa-hello-first/
make backup                            # every management volume -> backups/<date-time>/*.tar.gz
```

**What you should see:** `Snapshot en results/byoa-hello-first` and
`Backup en backups/20261212-214500` (these two scripts still print in Spanish).

### 5.5 After a Docker or PC restart

The containers start again by themselves, but the **latency rules (netem) are lost**:
they live in the network of each node container. The links then have almost no delay
and your results would be wrong.

```bash
make status          # wait until every node is Ready
make netem-reapply
make verify          # expect RESULT: 35 passed, 0 failed
```

**What you should see:** `make netem-reapply` prints one line per node that lost its
rules, starting with `  - ` (for example `  - edge-1 (k3d-continuum-agent-0): netem on 6
links: ...`), and then one line per re-applied node (`    k3d-continuum-agent-0: 6
links`). If nothing was lost it prints `netem: every node has its rules`.
`make netem-reapply DRY_RUN=1` only says which nodes miss their rules.

> **If it fails**
> - `ABORTED: the cluster differs from the scenario in more than netem`: the topology in
>   `local.mk` is not the one the cluster was created with. Fix `local.mk`;
>   `netem-reapply` refuses on purpose so it never recreates the cluster.
> - The same message with `create cluster continuum: ...` below it: there is no cluster.
>   Run `make stack-up`.

### 5.6 Laptops: do not let the PC sleep during runs

A run lasts many minutes; a series of seeds can last hours. If the PC sleeps, the
testbed freezes, the run is marked as stalled and `macon report` drops that seed. Before
a long run:

- **Windows**: *Settings > System > Power* (or *Power & battery*): set *sleep* to
  *Never* while plugged in. Keep the lid open, or set the lid action to *Do nothing*.
- **macOS**: run the command under `caffeinate`, for example
  `caffeinate -i python3 -m macon run scenarios/byoa-hello.yaml`.
- **Linux (not WSL)**: `systemd-inhibit --what=idle:sleep python3 -m macon run scenarios/byoa-hello.yaml`.

Keep the charger connected, and avoid heavy programs during a run: all nodes share your
PC's CPU.

---

Next: [03-customize.md](03-customize.md)
