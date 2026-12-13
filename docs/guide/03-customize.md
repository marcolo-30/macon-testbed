# 3. Make your own experiments

You have installed the testbed ([01-install.md](01-install.md)) and run a first
experiment ([02-first-run.md](02-first-run.md)). This page shows how to change
the experiment: the nodes, the network, the application, the load, and the
policy the agents use.

Everything starts from one file: the **scenario file**. A scenario is a YAML file
in `scenarios/` that describes one experiment. Every `macon` command reads the
same file, so the preview, the cluster, the apps, the agents and the runs always
agree.

Contents:

1. [Anatomy of a scenario file](#1-anatomy-of-a-scenario-file)
2. [Loads](#2-loads)
3. [Bringing your own app](#3-bringing-your-own-app)
4. [Choosing a policy](#4-choosing-a-policy)
5. [Worked example: reactive vs proactive on a bigger fog](#5-worked-example-reactive-vs-proactive-on-a-bigger-fog)

All the commands on this page run from the repository root:

```bash
cd ~/projects/macon-testbed
```

Two commands are safe at every step. They read the file and change nothing:

```bash
python3 -m macon validate scenarios/my-first.yaml   # is the file correct?
python3 -m macon topology scenarios/my-first.yaml   # what would it build?
```

If a scenario is wrong, both print `invalid scenario: <what to fix>` and exit
with code 2. Unknown keys are errors too, so a typo never passes silently.

---

## 1. Anatomy of a scenario file

We build a scenario step by step, from an empty file. Create
`scenarios/my-first.yaml` and add each block as you read.

### 1.1 The name

```yaml
name: my-first
```

The name goes into run ids (`my-first-reactive-s1`) and namespaces. Use only
lowercase letters, digits and `-`, at most 40 characters.

Try it now:

```bash
python3 -m macon validate scenarios/my-first.yaml
```

**What you should see:**

```
invalid scenario: scenario: missing required key 'topology'
```

That is expected: `name` and `topology` are the only required keys.

### 1.2 The topology

The **topology** is the set of nodes and how they hang together. The testbed
emulates three **tiers** (levels):

- **edge**: small devices near the users (by default 1 CPU, 1 GB, profile `rpi`).
- **fog**: gateways that group some edges (by default 2 CPU, 2 GB, profile `gateway`).
- **cloud**: big remote machines (by default 4 CPU, 4 GB, profile `vm`).

Each node is a Docker container that acts as one Kubernetes **worker** (a machine
that runs pods). Add this to the file:

```yaml
name: my-first
topology:
  fogs:
    fog-1: {edges: 2}
    fog-2: {edges: 2}
  clouds: 1
  ram_budget_mb: 13000
```

- `fogs`: one entry per fog, with its number of edges. Fogs must be named
  `fog-1`, `fog-2`, ... without gaps. A fog may have `edges: 0`.
- `clouds`: number of cloud nodes (`cloud-1`, `cloud-2`, ...). Default 0.
- `ram_budget_mb`: a safety limit. The memory ceilings of all nodes must add up
  to at most this value. Default 13000.

Edges are numbered across fogs in order: fog-1's edges come first. Here edge-1
and edge-2 hang from fog-1, edge-3 and edge-4 from fog-2.

```bash
python3 -m macon validate scenarios/my-first.yaml
python3 -m macon topology scenarios/my-first.yaml
```

**What you should see:** `my-first: valid`, then a preview that starts like this:

```
scenario my-first (.../scenarios/my-first.yaml)

nodes: 7 workers (default tier profiles; * = own values; k3d container in brackets)
  edge-1    edge   rpi        1 cpu  1024 MB  parent fog-1  domain d1  [agent-0]
  edge-2    edge   rpi        1 cpu  1024 MB  parent fog-1  domain d1  [agent-1]
  edge-3    edge   rpi        1 cpu  1024 MB  parent fog-2  domain d2  [agent-2]
  edge-4    edge   rpi        1 cpu  1024 MB  parent fog-2  domain d2  [agent-3]
  fog-1     fog    gateway    2 cpu  2048 MB                domain d1  [agent-4]
  fog-2     fog    gateway    2 cpu  2048 MB                domain d2  [agent-5]
  cloud-1   cloud  vm         4 cpu  4096 MB                           [agent-6]
```

and further down the links, `RAM ceilings: 12288 / 13000 MB budget`, and at
the end

```
infra: backend k3d, k3d cluster continuum (`macon infra plan` previews the changes)
make: FOG=2 EDGE_PER_FOG=2 CLOUD=1 RAM_BUDGET_MB=13000
```

This is the default 7-worker cluster: the `make:` line gives the `local.mk`
values that build exactly the same cluster with `make cluster-up`.

> **If it fails**
> - `fogs must be numbered from 1 without gaps`: rename your fogs `fog-1`, `fog-2`, ...
> - `the cluster needs between 2 and 16`: the testbed supports 2 to 16 workers
>   (the network emulation has one slot per peer, at most 16).
> - `worker memory ceilings add up to ... above ram_budget_mb`: remove nodes,
>   give some nodes less memory (next step) or raise `ram_budget_mb`. The
>   ceilings are limits, not reservations, but keep them near the RAM your
>   machine really has.

### 1.3 Node and link profiles

A **node profile** is the hardware of a node: CPU quota (`cpus`), memory ceiling
(`memory_mb`) and a name (`profile`, which becomes the node label
`continuum/profile`). A **link profile** is the network between two nodes:
round-trip time (`rtt_ms`), jitter (`jitter_ms`), packet loss (`loss_pct`) and
bandwidth (`rate_mbit`, 0 = no limit).

Every value is optional. What you leave out keeps the defaults of
`macon/infra/defaults.py` (the design values of the emulated continuum). You can set values in three places:

| Where | Keys | Applies to |
|---|---|---|
| `topology.tier_profiles.<edge\|fog\|cloud>` | `profile`, `cpus`, `memory_mb` | every node of that tier |
| `topology.fogs.<fog>` (next to `edges`) | `profile`, `cpus`, `memory_mb` | that fog |
| `topology.nodes.<node>` | `profile`, `cpus`, `memory_mb` | that node (edge-N, fog-N or cloud-N of this topology) |
| `topology.link_profiles.<relation>` | `rtt_ms`, `jitter_ms`, `loss_pct`, `rate_mbit` | every link of that relation |

A node's own values win over its tier's. Do not set the same field for a fog in
both `fogs.<fog>` and `nodes.<fog>`: that is an error. Rules: `cpus` > 0
(fractions allowed), `memory_mb` an integer >= 64, numbers >= 0, `loss_pct` at
most 100.

The link **relations** are:

| Relation | Between | Default RTT |
|---|---|---|
| `edge-fog-same` | an edge and its own fog | 10 ms |
| `edge-fog-other` | an edge and another fog | 30 ms |
| `edge-edge-same` | two edges of the same fog | 20 ms |
| `edge-edge-other` | two edges of different fogs | 40 ms |
| `fog-fog` | two fogs | 20 ms |
| `cloud-fog` | a cloud and a fog | 40 ms |
| `cloud-edge` | a cloud and an edge | 50 ms |
| `cloud-cloud` | two clouds | 2 ms |

These are design assumptions, not measurements. Each side of a link delays its
outgoing packets by half the RTT.

**One rule to remember: a profile name means one CPU quota.** The agents size a
node by its profile label. So two nodes with the same `profile` but different
`cpus` are rejected. When you give a node more CPU, also give it its own profile
name. For example, this is wrong:

```yaml
    fog-1: {edges: 2, cpus: 3}        # still profile "gateway", like fog-2
```

```
invalid scenario: topology: profile 'gateway' has 3 cpus on fog-1 but 2 on fog-2; a profile name means one CPU quota (the agents size nodes by profile): give fog-2 its own profile
```

(The message names the second node it found; the fix is the same: give the
changed node a new name.) This is right:

```yaml
    fog-1: {edges: 2, cpus: 3, memory_mb: 3072, profile: gateway-xl}
```

The bundled `scenarios/hetero.yaml` uses all three places. Copy its topology
block into your file to try it:

```yaml
name: my-first
topology:
  fogs:
    fog-1: {edges: 2, cpus: 3, memory_mb: 3072, profile: gateway-xl}
    fog-2: {edges: 2}
  clouds: 1
  ram_budget_mb: 13000
  nodes:
    edge-2: {cpus: 2, memory_mb: 1536, profile: rpi5}
  tier_profiles:
    cloud: {memory_mb: 3072}
  link_profiles:
    edge-fog-same: {rtt_ms: 6, jitter_ms: 0.5}
    cloud-edge: {rtt_ms: 80, jitter_ms: 8, rate_mbit: 10}
```

It has a bigger fog-1, a faster edge-2 (`rpi5`), a smaller cloud VM, shorter
edge-to-own-fog links and a slow edge-to-cloud WAN (wide area network).

```bash
python3 -m macon topology scenarios/my-first.yaml
```

**What you should see:** a `*` after the memory of the nodes with their own
values, and the changed links:

```
  edge-2    edge   rpi5       2 cpu  1536 MB* parent fog-1  domain d1  [agent-1]
  fog-1     fog    gateway-xl 3 cpu  3072 MB*               domain d1  [agent-4]
  cloud-1   cloud  vm         4 cpu  3072 MB                           [agent-6]
  ...
    edge-1 <-> fog-1    edge-fog-same       6 ms  jitter 0.5 ms  loss 0.5%  100 Mbit/s
    edge-1 <-> cloud-1  cloud-edge         80 ms  jitter 8 ms  loss 0.5%  10 Mbit/s
```

The `nodes:` and `links:` headers now say `design values from the scenario`,
and the `make:` line is gone: the four `make` values cannot describe these
nodes, so this cluster can only be built from the scenario file
(`python3 -m macon up scenarios/my-first.yaml --yes`, or
`python3 -m macon infra up scenarios/my-first.yaml` for the cluster alone).

**What happens to a running cluster.** Not every change costs the same:

- Changing the **number of nodes** (fogs, edges, clouds) **recreates the
  cluster** (a few minutes; the apps are deployed again).
- Changing **CPU, memory, profile names or link values** only **updates** the
  existing nodes and their network rules.

To see what would change before you apply anything:

```bash
python3 -m macon plan scenarios/my-first.yaml    # compares with the live cluster, applies nothing
```

It prints either `no changes: the cluster matches the scenario`, or one line per
change, each starting with `  - ` (a label, a CPU or memory limit, the netem
rules of a node, or `recreate cluster continuum (...)` when the node set
differs). `make cluster-plan` does the same for the `local.mk` values.

`macon up` changes the cluster only when you add `--yes`. After that, keep using
the same scenario: a plain `make cluster-up` would put the defaults back. To
check a live cluster against the scenario's own values, use
`python3 -m macon verify scenarios/my-first.yaml`.

> **If it fails**
> - `unknown key(s) cpu (allowed: edges, profile, cpus, memory_mb)`: a typo; the
>   key is `cpus`.
> - `topology.nodes: unknown node 'edge-5'`: that node does not exist in this
>   topology. Run `macon topology` to see the node names.
> - `... also set in topology.fogs.fog-1; set it in one place`: remove one of
>   the two.

### 1.4 Domains

A **domain** is a group of fogs plus all their edges. Each domain gets its own
**agent** (the MACON program that watches the apps and decides where they
run). The agent runs as a pod on the domain's first fog. It can move an app's
components to any node of its domain without asking anyone. To use a node outside
its domain, it negotiates with the other agents (the **Contract Net** protocol,
see the [glossary](glossary.md)).

```yaml
domains:
  d1: {fogs: [fog-1]}
  d2: {fogs: [fog-2]}
```

This is also the default: when you omit `domains`, every fog gets its own domain
(`d1` = fog-1 and its edges, `d2` = fog-2 and its edges, ...). A fog that you do
not list gets its own domain `d<i>`. A fog belongs to at most one domain. To put
two fogs under one agent, write `d1: {fogs: [fog-1, fog-2]}` (see
`scenarios/one-domain-two-fogs.yaml`).

Cloud nodes belong to no domain. They are offered to the domain agents by a
**cloud agent** (section 1.6).

```bash
python3 -m macon topology scenarios/my-first.yaml
```

**What you should see:**

```
domains (one agent each):
  d1: fogs fog-1; nodes fog-1, edge-1, edge-2
  d2: fogs fog-2; nodes fog-2, edge-3, edge-4
clouds: cloud-1 (one monitor-only agent each)
```

> **If it fails**
> - `domains: fog-1 is in both 'd1' and 'd2'`: a fog can be in only one domain.
> - `... its default domain name 'd2' is taken`: a fog you did not list wants
>   the name `d2`, but you used it for another domain. List that fog explicitly.

### 1.5 Apps

`apps` is a list of the applications to run. Each app has:

| Key | Required | Meaning |
|---|---|---|
| `name` | yes | `[a-z0-9-]+`, at most 59 characters; its namespace is `app-<name>` |
| `type` | yes | `ubench`, `container` or `qos-app` (below) |
| `domain` | yes | the domain whose agent manages it |
| `qos` | yes | how the app's quality of service is measured (below) |
| `spec` | for `ubench` and `container` | the app description (a file relative to the repo root) |
| `load` | no | `{profile, seed, scale}`; default `{profile: ramp, seed: 1, scale: 1.0}` |
| `params` | no | type-specific options (used by `qos-app`) |

**Types:**

- `ubench`: a microservice graph inspired by µBench. Each service burns CPU (or
  memory, I/O, sleep), then calls the next ones. `spec` points at a graph, for
  example `apps/ubench/examples/chain-3.yaml` (gateway -> logic -> store, with
  `logic` migrable). Other examples: `fanout.yaml`, `mixed.yaml`. Format:
  `apps/ubench/README.md`.
- `container`: your own images, no Python code needed. See section 3.
- `qos-app`: the old single-service app of v0.3. No `spec`; optional `params`:
  `image`, `node`, `workers`, `tiers`. QoS kind `simple`.

**QoS** (quality of service) is a number between 0 and 1, higher is better. The
app computes it over the last 30 s and exports it as the metric `app_qos`. The
agents act on it. Three kinds:

```yaml
qos: {kind: simple, slo_ms: 300}
```

`simple`: the fraction of requests that finished within the **SLO** (service
level objective, here 300 ms). Failed requests count as outside.

```yaml
qos: {kind: graded, slo_ms: 300, tau_ms: 1000}
```

`graded`: each request scores 1 within the SLO and less the later it is
(`exp(-(latency - slo) / tau)`: 1 s late scores 0.37 with `tau_ms: 1000`, the
default). Failed requests score 0. QoS then falls gradually as a queue builds up,
instead of all at once. The v0.7 comparison uses it.

```yaml
qos:
  kind: composite
  terms:
    - {metric: latency, slo_ms: 300, weight: 0.6}
    - {metric: throughput, weight: 0.3}
    - {metric: errors, weight: 0.1}
```

`composite`: a weighted sum of `latency` (as `simple`; needs `slo_ms`),
`throughput` (completed / arrived) and `errors` (1 - error ratio). Each metric at
most once. The weights are normalised to sum 1.

**Load** is the traffic sent to the app by k6 (a load generator) during each run:
`profile` is a file `loadgen/profiles/<profile>.json` (section 2), `seed` picks
one random version of that profile, `scale` multiplies all the rates (0.5 = half
the traffic).

Add one app to your file:

```yaml
apps:
  - name: chain
    type: ubench
    domain: d1
    spec: apps/ubench/examples/chain-3.yaml
    qos: {kind: graded, slo_ms: 300, tau_ms: 1000}
    load: {profile: ramp-burst, seed: 1, scale: 1.0}
```

```bash
python3 -m macon validate scenarios/my-first.yaml
python3 -m macon topology scenarios/my-first.yaml
```

**What you should see:** `my-first: valid` and, near the end:

```
apps:
  chain (ubench) domain d1, namespace app-chain, qos graded, load ramp-burst x1.0
```

Several apps are fine (`scenarios/two-apps.yaml` runs two apps in one domain).
The agent of that domain manages all of them, one migration at a time.

> **If it fails**
> - `load.profile: loadgen/profiles/<x>.json not found`: list the profiles with
>   `make load-profiles` or `ls loadgen/profiles/`.
> - `qos.kind: must be 'simple', 'graded' or 'composite'`, `the latency term
>   needs slo_ms`: fix the `qos` block.
> - `<scenario>: app <name>: cannot read container spec ...` (or a graph error):
>   `macon validate` also opens each app's `spec` file; fix the path or the spec it names.

### 1.6 Agents

The `agents` block says how the agents decide. All keys are optional:

```yaml
agents:
  policy: reactive
  params: {return: rule}
  arm_params:
    proactive: {model: ml/models/tree-chain-h30.pkl, p_min: 0.7}
  per_app:
    chain: {priority: 1, params: {qos_min: 0.85}}
  env: {COOLDOWN_S: "30"}
  cloud_agent: true
```

| Key | Default | Meaning |
|---|---|---|
| `policy` | `passive` | The policy of the arm `reactive` (section 1.7): `passive` or a file name in `agent/policies/` without `.py` |
| `params` | `{}` | Policy parameters for every arm with agents (section 4) |
| `arm_params` | none | `{arm: {param: value}}`: parameters of one arm, merged over `params` |
| `per_app` | none | `{app: {priority, params}}`: per app. `priority`: when several apps of one agent want a move, the lowest number moves first. `params`: merged over the others, for that app |
| `env` | none | Extra environment variables of every agent pod (see `agent/README.md`, "Configuration reference"; e.g. `COOLDOWN_S`, the pause after a migration, default 20 s) |
| `cloud_agent` | `true` | One monitor-only agent per cloud node. It manages no app; it offers its cloud node to the domain agents. Without it, no agent offers the cloud |

A **policy** is the decision logic of an agent: *when* to move a component and
*where*. Section 4 explains the included ones.

> **Careful:** the default `policy` is `passive` (never moves). If you leave out
> the `agents` block, the arm `reactive` runs a passive agent. Write
> `policy: reactive` explicitly.

### 1.7 Arms and seeds

An **arm** is one way of managing the app. One experiment compares several arms
on the same load.

| Arm | What runs |
|---|---|
| `none` | No agents. The app stays where it started (the floor) |
| `cloud` | No agents. Every migrable component is moved to the first cloud node before the load (needs `clouds: 1` or more) |
| `reactive` | Agents with `agents.policy` |
| any other name | Agents with the policy file of that name, e.g. `proactive` = `agent/policies/proactive.py` |

A **seed** is a number that fixes the random choices of the load profile. During
`macon run`, the run's seed is used for the load of every app (the app's own
`load.seed` is used only outside `macon run`). So **every arm gets exactly the
same load for a given seed**: you compare arms run by run (a *paired*
comparison). `macon report` uses the Wilcoxon signed-rank test, paired by seed.

```yaml
arms: [none, reactive]
seeds: [1, 2, 3]
```

Defaults: `arms: [reactive]`, `seeds: [1]`. No duplicates. `macon run` executes
every arm x seed; the run id is `<scenario>-<arm>-s<seed>` and the results go to
`results/<run-id>/`.

**Why several seeds?** One run tells you little. Two runs of the same load can
differ by 10-20 % on a shared PC. Several seeds give you several pairs, so you
can see whether one arm is better *most of the time*, not by luck. Three seeds
is a smoke test; the v0.7 comparison (`scenarios/ub-4arms.yaml`) used 10.

**The arm order rotates per seed.** Seed 1 runs `none, reactive`; seed 2 runs
`reactive, none`, and so on. So no arm always runs first, on a "fresh" testbed.

Your complete file now looks like this:

```yaml
name: my-first
topology:
  fogs:
    fog-1: {edges: 2, cpus: 3, memory_mb: 3072, profile: gateway-xl}
    fog-2: {edges: 2}
  clouds: 1
  ram_budget_mb: 13000
  nodes:
    edge-2: {cpus: 2, memory_mb: 1536, profile: rpi5}
  tier_profiles:
    cloud: {memory_mb: 3072}
  link_profiles:
    edge-fog-same: {rtt_ms: 6, jitter_ms: 0.5}
    cloud-edge: {rtt_ms: 80, jitter_ms: 8, rate_mbit: 10}
domains:
  d1: {fogs: [fog-1]}
  d2: {fogs: [fog-2]}
apps:
  - name: chain
    type: ubench
    domain: d1
    spec: apps/ubench/examples/chain-3.yaml
    qos: {kind: graded, slo_ms: 300, tau_ms: 1000}
    load: {profile: ramp-burst, seed: 1, scale: 1.0}
agents:
  policy: reactive
  params: {return: rule}
  cloud_agent: true
arms: [none, reactive]
seeds: [1, 2, 3]
```

```bash
python3 -m macon validate scenarios/my-first.yaml
python3 -m macon topology scenarios/my-first.yaml | tail -6
```

**What you should see:**

```
my-first: valid
...
agents: policy reactive params {"return": "rule"}
runs: arms ['none', 'reactive'] x seeds [1, 2, 3]
```

Then run it as in [02-first-run.md](02-first-run.md):

```bash
git add scenarios/my-first.yaml && git commit -m "scenario my-first"
python3 -m macon up     scenarios/my-first.yaml --yes   # --yes: the cluster differs from the default
python3 -m macon run    scenarios/my-first.yaml
python3 -m macon report scenarios/my-first.yaml
```

> **If it fails**
> - `macon run` refuses to start with uncommitted changes (the git SHA goes into
>   every result). Commit your scenario first (or use `--allow-dirty` for a test).
> - `macon run` refuses to overwrite existing results. Use new seeds, or move the
>   old `results/my-first-*` folders away.
> - `arms: 'cloud' needs a cloud node`: add `clouds: 1`.
> - `arms: unknown arm 'x'`: there is no `agent/policies/x.py`.

---

## 2. Loads

A **load profile** describes how many requests per second k6 sends over time.
The profiles live in `loadgen/profiles/`. List them:

```bash
make load-profiles
```

| Profile | Shape | Length |
|---|---|---|
| `ramp` | the original v0.3 ramp: 5 -> 12 -> 25 -> 5 req/s. No randomness: every seed gives the same load | 2.5 min |
| `ramp-burst` | three bursts that build up over 60-75 s to just above what one edge core serves, a plateau, a ramp down and a quiet period. QoS degrades gradually, so a trend is visible before the breach. Used by `ub-4arms` | about 10.5 min |
| `onoff` | a square wave between light (4-6 req/s) and saturating (24-28 req/s) load, 3 bursts. Tests that a policy moves out and back without oscillating | about 6 min |
| `onoff-long` | the same with 5 bursts: more move/return cycles per run | about 9-11 min |
| `mixed` | two cycles of baseline, short spike, high plateau, sine wave and random walk | about 10-11 min |

(Lengths measured for seeds 1 and 2; other seeds differ a little.)

A profile is a list of **segments** (`hold`, `ramp`, `spike`, `sine`, `onoff`,
`walk`). A number written as a range `[min, max]` is drawn at random per cycle.
The **seed** fixes these draws: the same profile and seed always give the same
schedule, byte for byte. That is why every arm of one seed sees the same load.
The segment format is at the top of `scripts/loadgen-schedule.py`. To make a new
profile, copy one of the JSON files under a new name; `load: {profile: <name>}`
then finds it.

To make an app lighter or heavier without a new profile, use `scale` (e.g.
`load: {profile: ramp-burst, scale: 0.8}`).

---

## 3. Bringing your own app

You can run the agents on your own application, in any language, without
writing Python code for the testbed. In short:

1. Your app sends a few OpenTelemetry metrics, mainly `app_qos` (0..1) and
   `app_arrivals_total` (requests that arrived). Python apps can use the small SDK
   in `apps/sdk/python`.
2. You describe its components in a **spec** file: image (pinned by digest) or a
   local build, port, which component receives the load (`entry: true`), which
   ones the agent may move (`migrable: true`, allowed `tiers`, initial `tier`).
3. In the scenario, the app has `type: container` and `spec: <your spec>`.
4. After `macon up`, `python3 -m macon validate <scenario> --live` checks in
   Prometheus that the metrics are really there.

Start from the templates:

- `scenarios/templates/app-spec.yaml` (the spec)
- `scenarios/templates/byoa.yaml` (the scenario)

The full walkthrough is [docs/bring-your-own-app.md](../bring-your-own-app.md);
the metrics contract is in [apps/sdk/README.md](../../apps/sdk/README.md). A
working example: `apps/examples/hello` with `scenarios/byoa-hello.yaml`.

---

## 4. Choosing a policy

Every policy answers two questions each cycle (every 5 s): **when** to move, and
**where**. *What* to move (which component) is chosen by the agent: the migrable
components, lowest `priority` first. A **migration** recreates the pod on the
new node (there is no live migration), so each move costs a short pause.

Parameters go in `agents.params` (all arms), `agents.arm_params.<arm>` (one
arm) or `agents.per_app.<app>.params` (one app). What you do not set keeps the
policy's default.

### passive

Never moves. The agent still monitors, so you get its metrics and events. Useful
as a baseline with the agents running. (Arm `none` is the baseline without
agents.)

### reactive

Moves **after** the QoS has dropped. Parameters (defaults from
`agent/policies/reactive.py`):

| Param | Default | What it does |
|---|---|---|
| `qos_min` | `0.8` | QoS threshold. Below it, the app needs a move |
| `sustain` | `1` | How many checks in a row (5 s each) QoS must be below `qos_min` before moving. 1 = a simple threshold |
| `min_dwell_s` | `60` | After a move, wait this long (counted from when the pod is Ready on the new node) before deciding again |
| `revisit_s` | `300` | Do not move back to a node the component left less than this ago, except its home. Prevents ping-pong between two nodes |
| `margin` | `0.05` | The best node must score at least this much better than staying |
| `local_min_fit` | `0.8` | A node of the domain is a candidate only if its free CPU covers this fraction of the demand |
| `fit_margin` | `1.3` | A node "fits" when its free CPU is 1.3 x the demand; a node that fits just barely loses to one with room to spare |
| `return` | `cost` | How to go back **home** (the node where the component started): `cost`, `rule` or `never` |
| `w_res`, `horizon_s` | `0.05`, `30` | With `return: cost`: go home when it is cheaper over the next `horizon_s` seconds, migration included. `w_res` is how much a core-second weighs against a second of SLO violation |
| `return_qos`, `return_sustain` | `0.95`, `6` | With `return: rule`: go home when QoS has been >= `return_qos` for `return_sustain` checks (30 s) and the current load fits at home |

*Where*: the best node of the agent's domain, scored by free CPU, latency to the
component's peers and tier cost. If no node of the domain is good enough, the
agent asks the other agents (Contract Net). The v0.7 comparison used
`return: rule` (back home in every quiet period).

### proactive

Moves **before** the QoS breaks. A decision tree (a small machine learning
model) estimates P(QoS < `qos_min` within the next 30 s). When that probability
reaches `p_min`, the agent moves. If QoS still falls below `qos_min`, it moves as
`reactive` would (fallback). *Where* and the return home are the same as
`reactive`, so the two differ only in *when* they act.

It has the `reactive` parameters plus:

| Param | Default | What it does |
|---|---|---|
| `model` | none (**required**) | the model file, a path relative to the repo (`.pkl` or `.json` from `ml/train_tree.py`). `macon` copies it into the agent's config |
| `p_min` | `0.7` | probability that triggers a move |
| `rearm_p` | `0.3` | after an alarm, the next one needs P to fall below this first (or the component to change node): one move per alarm |

**A model belongs to one application.** The bundled
`ml/models/tree-chain-h30.pkl` was trained on µBench `chain-3` (app `chain`, graded
QoS, `ramp-burst` load, seeds 1-10 of `scenarios/ub-data.yaml`, starting on a
1-CPU edge). Use it only for that app. For another app, train your own model
(details in [ml/README.md](../../ml/README.md)):

```bash
# 1. runs without agents: a scenario with arms: [none] and several seeds (like scenarios/ub-data.yaml)
python3 -m macon run scenarios/<scenario>.yaml
# 2. dataset with the metrics the proactive policy itself reads
python3 ml/build_dataset.py --runs '<scenario>-none-s*' --policy proactive --horizon 30 --name <app>-h30
# 3. train the tree -> ml/models/tree-<app>-h30.pkl and .json
make ml-train ML_NAME=<app>-h30
# 4. optional: replay what the policies would have done
make ml-simulate ML_NAME=<app>-h30
```

Then use it in the scenario:

```yaml
agents:
  arm_params:
    proactive: {model: ml/models/tree-<app>-h30.pkl, p_min: 0.7}
```

Use different seeds for the comparison than for training, so the model is
tested on loads it has never seen (`ub-4arms` trains on 1-10, compares on 11-20).

### Legacy policies

`agent/policies/legacy/` holds the older policies (`threshold`,
`qos_threshold`, `qos_cnp`, `proactive_trend`, `proactive_tree`). They are kept
to reproduce the v0.4-v0.6 results with the compose setups (`agent/README.md`,
end). They expect the metrics of those older apps; do not use them for new
scenarios.

### Writing a new policy

A policy is one Python file in `agent/policies/` with a class `CustomPolicy`.
The minimal skeleton (from `agent/README.md`, "Writing a policy"):

```python
# agent/policies/mypolicy.py  (`Policy` is injected: no import needed)
import policy_lib as lib              # helpers the agent offers (optional)

class CustomPolicy(Policy):
    DEFAULTS = {"qos_min": 0.8}       # params, overridden by the scenario

    def get_required_metrics(self):   # what the Monitor queries (PromQL)
        return {"app_qos": 'avg(app_qos{app="{app}"})'}

    def should_migrate(self):         # every cycle: does the state need a move?
        return (self.agent.knowledge.get("app_qos") or 1.0) < float(self.param("qos_min"))

    def select_target_node(self):     # where: a node, lib.REMOTE, or None to stay
        node, scores = lib.best_node(self.agent, self.agent.target_component,
                                     qos=self.agent.knowledge.get("app_qos"))
        return node
```

- `{app}`, `{namespace}`, `{component}`, `{cpu_s}` in the queries are filled in
  by the agent, so the policy works for any app.
- The file name is the arm name: `arms: [none, reactive, mypolicy]`. Its
  parameters go in `agents.arm_params.mypolicy`.
- The policies are built into the agent image. `python3 -m macon up
  <scenario>` rebuilds it (unless `--no-build`); `macon run` does not. Commit the
  file before `macon run`.
- What a policy can read, the helpers in `agent/policy_lib.py`, and the unit
  tests (`agent/tests/`) are described in `agent/README.md`. `reactive.py` is a
  good full example.

> **Careful with the arm name `reactive`.** It runs `agents.policy`, not
> necessarily `reactive.py`. When you compare `reactive` with another policy,
> keep `agents.policy: reactive`.

---

## 5. Worked example: reactive vs proactive on a bigger fog

Question: if fog-1 has 4 CPUs instead of 2, does acting early (proactive) still
beat acting late (reactive)? We keep the app, QoS and load of `ub-4arms`, so the
bundled model applies, and run 5 seeds the model has never seen.

Create `scenarios/bigger-fog.yaml`:

```yaml
# Reactive vs proactive with a bigger fog-1 (4 cpu), 5 seeds.
# Same app, QoS and load as ub-4arms, so the bundled model tree-chain-h30 applies.
name: bigger-fog
topology:
  fogs:
    fog-1: {edges: 2, cpus: 4, memory_mb: 3072, profile: gateway-xl}
    fog-2: {edges: 2}
  clouds: 1
  ram_budget_mb: 13000
  tier_profiles:
    cloud: {memory_mb: 3072}       # keeps the RAM ceilings within the budget
domains:
  d1: {fogs: [fog-1]}
  d2: {fogs: [fog-2]}
apps:
  - name: chain
    type: ubench
    domain: d1
    spec: apps/ubench/examples/chain-3.yaml
    qos: {kind: graded, slo_ms: 300, tau_ms: 1000}
    load: {profile: ramp-burst, seed: 1, scale: 1.0}
agents:
  policy: reactive
  params: {return: rule}
  arm_params:
    proactive: {model: ml/models/tree-chain-h30.pkl, p_min: 0.7}
  cloud_agent: true
arms: [none, reactive, proactive]
seeds: [21, 22, 23, 24, 25]
```

Why each choice:

- `fog-1` gets 4 CPUs and its own profile name `gateway-xl` (one profile = one
  CPU quota). Its memory goes to 3072 MB, so the cloud drops to 3072 MB to stay
  within the 13000 MB budget (4 x 1024 + 3072 + 2048 + 3072 = 12288).
- The node count is still 7, so an existing default cluster is updated, not
  recreated.
- `none` is kept as the floor: it shows how bad things get without agents.
- `params: {return: rule}` applies to both agent arms; only `proactive` gets the
  model.
- Seeds 21-25: the model was trained on seeds 1-10.

Check it:

```bash
python3 -m macon validate scenarios/bigger-fog.yaml
python3 -m macon topology scenarios/bigger-fog.yaml
```

**What you should see:**

```
bigger-fog: valid
...
  fog-1     fog    gateway-xl 4 cpu  3072 MB*               domain d1  [agent-4]
...
RAM ceilings: 12288 / 13000 MB budget
...
runs: arms ['none', 'reactive', 'proactive'] x seeds [21, 22, 23, 24, 25]

infra: backend k3d, k3d cluster continuum (`macon infra plan` previews the changes)
```

There is no `make:` line: fog-1 has its own values, so build this cluster from
the scenario (next block), not with `make cluster-up`.

Preview the cluster change, then run:

```bash
python3 -m macon plan   scenarios/bigger-fog.yaml        # what changes (applies nothing)
git add scenarios/bigger-fog.yaml && git commit -m "scenario bigger-fog"
python3 -m macon up     scenarios/bigger-fog.yaml --yes
python3 -m macon run    scenarios/bigger-fog.yaml
python3 -m macon report scenarios/bigger-fog.yaml
```

That is 3 arms x 5 seeds = 15 runs. The order is
`none, reactive, proactive` for seed 21, `reactive, proactive, none` for seed
22, and so on. Each run takes the load (about 10.5 min) plus a few minutes of
reset, settling and recovery, so plan roughly 3-4 hours. Keep the PC awake: a
run during which the testbed stalled is flagged in its manifest, and
`macon report` drops that seed from every arm.

**What you should see at the end:** `results/bigger-fog-<arm>-s<seed>/` for the
15 runs, and `results/bigger-fog-report/summary.md` with medians per arm and,
for each pair of arms, the paired Wilcoxon test. With 5 seeds, treat the result
as a first look; 10 seeds give a firmer answer.

> **If it fails**
> - `policy model ml/models/tree-chain-h30.pkl not found`: the path is relative to
>   the repo root; check it with `ls ml/models/`.
> - `profile 'gateway' has 4 cpus on fog-1 ...`: you removed `profile:
>   gateway-xl`; put it back.
> - The proactive arm never moves early: check `p_min` and that the app, QoS and
>   load match what the model was trained on.

---

More: [glossary.md](glossary.md) (every term on this page) and
[faq.md](faq.md) (common questions and problems). Reference: the scenario
contract [docs/scenario.md](../scenario.md) and the agent
[agent/README.md](../../agent/README.md).
