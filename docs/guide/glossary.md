# Glossary

Short definitions of the terms used in this repo, in alphabetical order. Each
entry says where to find the thing in this repo ("in this repo:").
Back to the [guide index](README.md).

**Agent (MACON agent)**
A program that watches one part of the continuum and acts on its own to keep
the applications healthy. Each agent runs a MAPE-K loop and can move
components to other nodes. There is one agent per domain, plus one
monitor-only agent per cloud node.
In this repo: `agent/agent.py`, documented in `agent/README.md`. In a scenario
the agents run as pods in the namespace `macon-agents`.

**Alloy** — see *Loki / Alloy*.

**app_qos**
The one number every application must publish: its quality of service, from 0
(bad) to 1 (perfect), computed over the last 30 seconds. With `kind: simple`
it is the fraction of requests that finished within the SLO.
In this repo: the QoS contract in `docs/scenario.md`, section 2; the Python
SDK in `apps/sdk/python/`.

**Arm**
One of the options compared in an experiment, like a "treatment" in a medical
trial. `none` = no agents; `cloud` = migrable components placed on the cloud
from the start, no agents; `reactive` = the scenario's policy; any other name
= the policy file of that name (for example `proactive`).
In this repo: the `arms:` list of a scenario file (`docs/scenario.md`).

**cgroup (control group)**
A Linux feature that limits how much CPU and memory a process may use. The
testbed uses it to make each node "small" or "big", even though all nodes run
on the same computer.
In this repo: the per-tier limits in `macon/infra/defaults.py`
(`TIER_PROFILES`), applied by the k3d infra backend (`macon/infra/k3d.py`) to
the node containers.

**Cloud**
The top tier of the continuum: few, big nodes, far from the users (high
latency). Here a cloud node has 4 CPUs and 4 GB.
In this repo: nodes `cloud-1`, `cloud-2`, ...; `clouds:` in a scenario,
`CLOUD=` for `make`.

**Cluster**
A group of machines (nodes) managed together by Kubernetes. Here the whole
cluster runs on your computer, inside Docker containers.
In this repo: the k3d cluster `continuum`, created by `make cluster-up`
(`macon/infra/k3d.py`), or a cluster you already have (see *Infra backend*).

**Collector (OTel Collector)**
The central OpenTelemetry service that receives metrics from every node and
passes them to Prometheus.
In this repo: service `otel-collector` in `compose.yaml`, config in
`management/`. Pods reach it at `host.k3d.internal:4317`.

**Component (migrable)**
One part of an application, run as its own Deployment (for example `front` and
`back` in the hello app). A component marked `migrable: true` may be moved by
an agent; the others stay where they start.
In this repo: the `components:` of an app spec, for example
`apps/examples/hello.yaml`; format in `apps/sdk/README.md`.

**Container**
A packaged program with everything it needs to run, isolated from the rest of
the computer. Docker runs containers from *images*.
In this repo: every service of the management plane, and every node of the
cluster, is a container.

**Contract Net (FIPA Contract Net Protocol)**
A standard way for agents to share work. One agent asks "who can host this
component?", the others offer a node or refuse, the asker accepts the best
offer, and the host keeps the node reserved until the component leaves. MACON
uses it when an agent has no good node in its own domain.
In this repo: `agent/cnp.py`; protocol in `agent/README.md`.

**Continuum (edge-fog-cloud continuum)**
The chain of computing places between the user and the data center: small
edge devices near the user, fog nodes in the middle, and the cloud far away.
The further away, the bigger the node and the higher the latency.
In this repo: the cluster built by `make cluster-up` (`macon/infra/`);
topology in the main `README.md`.

**Control plane**
The Kubernetes node that runs the cluster's own services (scheduler, DNS). It
does not run the applications.
In this repo: `k3d-continuum-server-0`, tainted so that only system pods and
the k6 load Job run there.

**Cost**
A number that says how expensive a run was, so arms can be compared on more
than QoS. `macon report` adds up core-seconds used on each tier times a tier
price (edge 1, fog 2, cloud 4). The older v0.4 setup used a cost J that also
counts SLO violations, lost requests and migrations.
In this repo: `macon/report.py` (`cost_units`); v0.4 weights in
`experiments/cost.json`.

**Deployment**
A Kubernetes object that keeps a number of copies (pods) of a program
running. Moving a component means changing its Deployment so the pod is
recreated on another node.
In this repo: one Deployment per component, in the namespace `app-<name>`.

**Digest (image digest)**
A unique fingerprint (`sha256:...`) of a container image. Pinning by digest
means the exact same image is used every time, so results can be reproduced.
In this repo: the `image:` lines of `compose.yaml`.

**Docker / Docker Compose**
Docker runs containers. Docker Compose starts several containers together from
one file.
In this repo: `compose.yaml` (project `macon`) describes the management
plane; `make up` / `make down` call Docker Compose.

**Domain**
A group of nodes managed by one agent: one or more fog nodes plus all their
edge nodes. By default each fog gets its own domain (`d1` = fog-1 and its
edges, ...).
In this repo: `domains:` in a scenario file (`docs/scenario.md`).

**Dwell (`min_dwell_s`)**
The minimum time a component must stay on a node after a move before the agent
may move it again (default 60 s). It counts from the moment the new pod is
Ready, so the QoS window has refreshed before the agent judges again. It stops
the agent from moving things back and forth too fast.
In this repo: `agent/policies/reactive.py` and `proactive.py` (`DEFAULTS`);
the fix is described in `docs/results/two-apps/README.md`.

**Edge**
The lowest tier: many small nodes close to the users, with low latency. Here
an edge node has 1 CPU and 1 GB (like a Raspberry Pi, profile `rpi`).
In this repo: nodes `edge-1`, `edge-2`, ...; each one hangs from a fog node.

**ejabberd / XMPP**
XMPP is a chat protocol; ejabberd is an XMPP server. The agents use it to send
messages to each other (for example during Contract Net).
In this repo: service `ejabberd` in `compose.yaml`, config in
`management/ejabberd/`, domain `macon.local`, admin page
<http://localhost:5280/admin>.

**Experiment / run**
An experiment is every arm x every seed of a scenario. A run is one arm with
one seed. Each run has an id `<scenario>-<arm>-s<seed>`.
In this repo: `python3 -m macon run scenarios/<name>.yaml`; output in
`results/<run-id>/`.

**Fog**
The middle tier: medium nodes (here 2 CPUs and 2 GB, profile `gateway`)
between the edge and the cloud. Each fog node is the parent of some edge
nodes.
In this repo: nodes `fog-1`, `fog-2`, ...; `fogs:` in a scenario, `FOG=` for
`make`.

**Grafana**
A web tool that draws charts and dashboards from Prometheus and Loki data.
In this repo: <http://localhost:3000>; dashboards as code in
`management/grafana/dashboards/` (`Continuum / Scenario run`,
`MAS (multi-agent)`, `Nodes`, `Network`, `QoS app`, `onco-pipeline`).

**Histogram / p95**
A histogram counts how many values fall in each range ("bucket"), for example
how many requests took 0-50 ms, 50-100 ms, and so on. The p95 (95th
percentile) is the value below which 95 % of the requests fall: "95 % of the
requests were faster than this". From a histogram it is an estimate that
depends on the buckets.
In this repo: `app_stage_duration_seconds` and `netprobe_rtt_seconds`; queries
with `histogram_quantile` in the agent's `metrics.conf`.

**Home (home node)**
The node where a component started. The `reactive` and `proactive` policies
bring a component back home when the load drops (the `return` parameter).
In this repo: `agent/README.md`, "Included" policies.

**Image (container image)**
The packaged file a container is started from. On the emulator, local images
are built and then copied into the cluster with `k3d image import`; real
clusters pull them from a registry, pinned by digest (`macon images list`).
In this repo: for example `macon-agent:dev`, `hello:dev`.

**Infra backend**
The part of the `macon` command that creates or connects the plane under test.
There are two. **k3d** (the default) builds the emulated continuum on your
computer: node containers, CPU / memory limits, labels and netem. **existing**
uses a Kubernetes cluster you already have (for example k3s on Raspberry Pis):
it labels the nodes and adds the measurement layer, but sets no CPU limits.
Both compare the scenario with the live cluster and change only what differs;
`macon plan` (or `make cluster-plan`) shows those changes without applying
them.
In this repo: `macon/infra/` (`k3d.py`, `existing.py`, defaults in
`defaults.py`); the `infra:` block of a scenario (`docs/scenario.md`);
`python3 -m macon infra up|down|plan|status|netem|topology`; real machines in
[04-cloud.md](04-cloud.md).

**Jitter**
How much the latency of a link varies around its average. A link with 10 ms
RTT and 2 ms jitter sometimes takes 8 ms, sometimes 12 ms.
In this repo: `jitter_ms` in the link profiles (`macon/infra/defaults.py`,
or a scenario).

**Job**
A Kubernetes object that runs a program until it finishes (instead of keeping
it running like a Deployment). The load generator runs as a Job.
In this repo: the k6 Jobs created by `macon run` and `make load-run`.

**k3d**
A tool that runs a small Kubernetes (k3s) inside Docker containers: each
container acts as one node. It makes a multi-node cluster possible on one
computer.
In this repo: called by the k3d infra backend (`macon/infra/k3d.py`); cluster name
`continuum`; node containers `k3d-continuum-agent-0`, `-1`, ...

**k6**
A load-testing tool that sends requests to an application at a planned rate.
It uses an open model: requests keep arriving even if the app is slow, like
real users.
In this repo: `loadgen/` (script and `profiles/`), run as a Job on the
control plane.

**kubeconfig**
A file with the address of a Kubernetes cluster and the credentials to use it.
`kubectl` reads it. Keep it private.
In this repo: `infra/.generated/kubeconfig-continuum.yaml`, written anew each
time the cluster is created.

**kubectl**
The command-line tool to look at and change a Kubernetes cluster.
In this repo:
`KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl get nodes -L continuum/name`.

**Kubernetes (k8s)**
A system that runs containers on a group of machines: it decides where each
container runs, restarts it if it fails, and connects them. MACON moves
components by telling Kubernetes on which node to run them.
In this repo: manifests in `k8s/`; the cluster from `make cluster-up`.

**Label (node label)**
A key-value tag on a Kubernetes object. Nodes are identified by labels, not
by container names: `continuum/name`, `continuum/tier`, `continuum/profile`,
`continuum/type`, `continuum/parent`.
In this repo: table "Node identity" in the main `README.md`.

**Link profile**
The design values of the network between two kinds of nodes: RTT, jitter,
loss and an optional rate limit. They are assumptions, not measurements.
In this repo: `LINK_PROFILES` in `macon/infra/defaults.py`; a scenario can override
them (`topology.link_profiles`, see `scenarios/hetero.yaml`).

**Load profile**
The shape of the load over time (for example three bursts). Together with a
seed it gives one exact schedule of requests per second.
In this repo: `loadgen/profiles/*.json` (`ramp`, `ramp-burst`, `onoff`,
`onoff-long`, `mixed`); `make load-profiles` lists them.

**Loki / Alloy**
Loki stores log lines; Alloy reads the agents' event files and sends them to
Loki. Grafana then shows each agent event as a plain sentence.
In this repo: services `loki` and `alloy` in `compose.yaml`; sentences from
`agent/narrate.py`.

**Loss (packet loss)**
The share of network packets that are dropped on a link.
In this repo: `loss_pct` in `link_profiles`.

**Management plane**
The services that watch and connect the experiment but are not part of it:
ejabberd, the OTel Collector, Prometheus, Grafana, Loki and Alloy.
In this repo: `compose.yaml`, configs in `management/`; `make up` /
`make down`.

**Manifest**
1. A Kubernetes YAML file that describes objects. 2. The `manifest.json` file
of a run: run id, arm, seed, policy, git SHA, times and health.
In this repo: (1) `k8s/`; (2) `results/<run-id>/manifest.json`.

**MAPE-K**
A classic loop for self-managing systems: **M**onitor (read metrics),
**A**nalyze (is something wrong?), **P**lan (what to do, where to move),
**E**xecute (do it), all sharing **K**nowledge. Each MACON agent runs this loop
every few seconds.
In this repo: the behaviours in `agent/agent.py`; explained in
`agent/README.md`.

**Migration**
Moving a component from one node to another. Here it means the agent changes
the Deployment's nodeSelector, Kubernetes stops the old pod and starts a new
one on the target node. There is no live migration: the component pauses
while the new pod starts.
In this repo: the Execute step of `agent/agent.py`; events
`migration_planned`, `migration_done` in `events.jsonl`.

**Monitor-only agent (cloud agent)**
An agent on a cloud node that manages no app. It only answers Contract Net
requests and offers its cloud node to the other agents.
In this repo: `cloud_agent: true` in a scenario (`docs/scenario.md`,
section 3).

**Namespace**
A named folder inside Kubernetes that groups objects. Each app of a scenario
gets `app-<name>`; the agents live in `macon-agents`.
In this repo: created by `macon up`.

**netem**
A Linux network emulator (`tc netem`) that adds delay, jitter and loss to
network traffic. The testbed uses it to make links between nodes look far
apart. The rules are lost when Docker or the computer restarts.
In this repo: applied by the k3d infra backend (`macon/infra/k3d.py`, same
rules as `scripts/netem-apply.sh`); restore with `make netem-reapply`.

**netprobe**
A small program on every node that measures the TCP connect time to every
other node every 2 s (about one RTT). It also tells whether the testbed
stalled.
In this repo: `tools/netprobe/`, DaemonSet in `k8s/base/netprobe.yaml`;
dashboard `Continuum / Network`.

**Node**
One machine in the cluster. Here each node is a Docker container that acts
like a separate small computer, with its own name, tier and limits.
In this repo: `edge-N`, `fog-N`, `cloud-N`; `make status` lists them.

**Node profile**
The hardware class of a node: its name, CPU quota and memory ceiling.
Defaults: edge `rpi` 1 CPU / 1 GB, fog `gateway` 2 CPU / 2 GB, cloud `vm`
4 CPU / 4 GB. One profile name means one CPU quota.
In this repo: `TIER_PROFILES` in `macon/infra/defaults.py`; per node in a scenario
(`topology.nodes`, see `scenarios/hetero.yaml`).

**nodeSelector**
A field of a Deployment that says on which node(s) its pods may run. MACON
sets it to `continuum/name: <node>` to move a component.
In this repo: patched by the agent's Execute step.

**OTel / OpenTelemetry**
An open standard and set of tools to send metrics, logs and traces from
programs. Each node runs an OTel agent that collects the node's metrics, and
the apps send their metrics to the OTel agent of their own node.
In this repo: `k8s/base/otel-agent.yaml`, one DaemonSet `otel-agent-<node>`
per node, in the namespace `observability`; OTLP ports 4317 and 4318.

**Paired seeds**
Running every arm with the same seeds, so each arm sees exactly the same load.
Results are then compared seed by seed (pair by pair), which removes the
effect of "this seed happened to be harder".
In this repo: `seeds:` in a scenario; `macon report` pairs the runs by seed.

**Plane under test**
The part of the testbed where the experiment happens: the cluster with its
nodes, links, apps and agents.
In this repo: `macon/infra/` (see *Infra backend*), `make cluster-up` /
`make cluster-down`.

**Pod**
The smallest thing Kubernetes runs: one or more containers that live together
on one node. When an agent moves a component, its pod is recreated on the
new node.
In this repo: `kubectl get pods -A -o wide` shows each pod and its node.

**Policy**
The rules an agent follows to decide *when* to move a component and *where*.
Policies are Python files and can be swapped while the agent runs. Included:
`passive` (never moves), `reactive` (moves after the QoS drops below a
threshold), `proactive` (moves when a model predicts the QoS will drop).
In this repo: `agent/policies/`, older ones in `agent/policies/legacy/`; how
to write one in `agent/README.md` and [03-customize.md](03-customize.md).

**Proactive policy**
The policy that acts before the QoS breaks: a decision tree predicts the
chance that the QoS drops below 0.8 within 30 s, and the agent moves when
that chance is high enough (`p_min`, default 0.7).
In this repo: `agent/policies/proactive.py`; the model in `ml/`
(`ml/README.md`).

**Prometheus**
A database for metrics over time. It stores every metric with labels, and you
ask it questions in a language called PromQL.
In this repo: service `prometheus` in `compose.yaml`,
<http://localhost:9090>; data in the volume `prometheus-data`;
`make snapshot RUN=<name>` saves a copy.

**PromQL**
The query language of Prometheus, for example
`avg(app_qos{app="hello"})`.
In this repo: the agent's `metrics.conf`, written per app by `macon`.

**QoS (quality of service)**
How well an application serves its users: fast answers, few errors. Here it
is the `app_qos` number from 0 to 1.

**QoS contract**
The agreement between an application and the agents: the app publishes
`app_qos` (and a few more series like `app_arrivals_total`), and the agents
need nothing else to manage it. `macon validate --live` checks it.
In this repo: `docs/scenario.md`, section 2; `apps/sdk/README.md`.

**Reactive policy**
The policy that moves a component after the QoS has dropped below `qos_min`
(default 0.8), and brings it home when the load fits there again.
In this repo: `agent/policies/reactive.py`.

**Results**
What an experiment writes: one folder per run with the manifest, logs and
agent events, and a report folder per scenario. Published results are kept in
git.
In this repo: `results/<run-id>/` and `results/<scenario>-report/` (ignored by
git); published ones in `docs/results/`.

**revisit_s**
How long a component may not go back to a node it just left (default 300 s),
except its home. Together with the dwell time it stops "ping-pong" moves
between nodes.
In this repo: `revisit_s` in `agent/policies/reactive.py` and `proactive.py`,
checked in `agent/policy_lib.py` (`best_node`); see
`docs/results/two-apps/README.md`.

**RTT (round-trip time)**
The time for a message to go from one node to another and back. The testbed
gives each kind of link a design RTT (for example 10 ms between an edge and
its fog) and applies half of it in each direction.
In this repo: the table in the main `README.md`; `make verify` compares the
measured RTT with the design values.

**Scenario**
One YAML file that describes a whole experiment: the topology, the domains,
the apps with their QoS and load, the agents' policy, and the arms and seeds.
The `macon` command reads it to build and run everything.
In this repo: `scenarios/*.yaml`; format in `docs/scenario.md`; templates in
`scenarios/templates/`.

**Seed**
A number that fixes the random choices of a load profile. The same profile
with the same seed always gives the same load, so runs can be repeated and
compared.
In this repo: `seeds:` in a scenario; `SEED=` for `make load-run`.

**ServiceAccount**
A Kubernetes identity for a program. Each agent has its own, with only the
permissions it needs (read nodes and pods, change only the migrable
Deployments).
In this repo: created by `macon/agents.py` (`agent/README.md`, "Running as a
pod").

**SLO (service level objective)**
The target a request must meet, for example "answer within 300 ms"
(`slo_ms: 300`).
In this repo: the `qos:` block of an app in a scenario.

**SPADE**
A Python framework to write multi-agent systems. SPADE agents talk to each
other over XMPP. The MACON agent is built with it.
In this repo: `agent/agent.py`; tested with SPADE 4.1.4.

**Stall**
A period when the whole testbed stopped, usually because the computer went to
sleep or the virtual machine froze. Metrics freeze and the load is delayed,
so the run is not valid. `macon run` records it, and `macon report` drops
that seed from every arm (`--keep-stalled` keeps it).
In this repo: `macon/health.py`; example in `docs/results/ub-4arms/README.md`
(seed 12).

**Terraform**
A tool that creates infrastructure from description files. The local testbed
does not use it any more (since v0.9 the `macon` command does that job, see
*Infra backend*); you need it only for the optional AWS module.
In this repo: `deploy/aws/` ([04-cloud.md](04-cloud.md), Part B).

**Tier**
The level of a node in the continuum: `edge`, `fog` or `cloud`.
In this repo: node label `continuum/tier`, Prometheus label `continuum_tier`.

**Topology**
How many nodes of each tier there are and how they hang from each other. Set
with `FOG`, `EDGE_PER_FOG`, `CLOUD` (and `RAM_BUDGET_MB`) for `make`, or with
`topology:` in a scenario.
In this repo: `make topology` and `python3 -m macon topology <scenario>`
preview it without applying anything.

**µBench (ubench)**
A general test application: a graph of small services, each doing some work
(CPU, memory, I/O) and calling the next ones. Inspired by µBench (Detti et
al.).
In this repo: `apps/ubench/` (`apps/ubench/README.md`); app `type: ubench` in
a scenario.

**Volume (Docker volume)**
Storage that Docker keeps outside a container, so the data survives when the
container is stopped. `make stack-down` keeps volumes; `make stack-nuke`
deletes them.
In this repo: `prometheus-data`, `ejabberd-db`, `grafana-data`, `agent-data`
and others; see `docs/persistence.md`.

**Wilcoxon signed-rank test**
A statistical test for paired results. For each seed it takes the difference
between two arms, ranks the differences by size and checks whether one arm is
better more often and by more than chance would explain. It gives a p-value:
the smaller, the stronger the evidence. With few seeds it cannot give a small
p-value at all.
In this repo: `macon report` (exact test, paired by seed);
`make compare` for the v0.4 setup.

**Worktree (git worktree)**
A second working folder of the same git repository, checked out on another
branch. It lets you work on two branches at once without cloning twice.
Remember that `macon run` checks the git state of the folder it runs in.
In this repo: created with `git worktree add <folder> <branch>`.

**WSL 2 (Windows Subsystem for Linux)**
A way to run Linux inside Windows. On Windows the testbed runs in WSL 2, with
Docker Desktop.
In this repo: main `README.md`, section "Windows (WSL 2)";
[01-install.md](01-install.md).
