# Scenarios (v0.7.0): shared contract

One scenario file describes an experiment: the continuum topology, the domains
(groups of nodes, each with its own agent), the applications, the agents and the
arms to compare. Three commands read the same file, so they never disagree:

```bash
python3 -m macon topology scenarios/example.yaml   # preview nodes, links, domains, RAM (applies nothing)
python3 -m macon up       scenarios/example.yaml   # cluster + apps + agents
python3 -m macon run      scenarios/example.yaml   # every arm x seed, results in results/<scenario>-<arm>-s<seed>/
python3 -m macon report   scenarios/example.yaml   # per-run QoS, migrations, cost; arms paired by seed
python3 -m macon down     scenarios/example.yaml
```

This document is the contract between the parts (scenario tooling, applications,
agents). Change it first, then the code.

## 1. Scenario file

```yaml
name: example                      # [a-z0-9-]+, used in run ids and namespaces
topology:
  fogs:                            # fog nodes, each with its own number of edges
    fog-1: {edges: 2}
    fog-2: {edges: 1}
  clouds: 1                        # 0 or more cloud nodes (cloud-1, cloud-2, ...)
  ram_budget_mb: 13000             # optional (default 13000)
  # Optional design values (section "Node and link profiles"); omitted = macon/infra/defaults.py
  tier_profiles:                   # partial per tier: edge | fog | cloud
    cloud: {memory_mb: 3072}       # keys: profile, cpus, memory_mb
  link_profiles:                   # partial per relation (the LINK_PROFILES keys of macon/infra/defaults.py)
    cloud-edge: {rtt_ms: 80, rate_mbit: 10}   # keys: rtt_ms, jitter_ms, loss_pct, rate_mbit
  nodes:                           # per-node values for any node (fogs may also carry them: fog-1: {edges: 2, cpus: 3})
    edge-2: {cpus: 2, memory_mb: 1536, profile: rpi5}
infra:                             # optional; default {backend: k3d} (section "Cluster (infra backends)")
  backend: k3d
domains:                           # optional; default: one domain per fog (d1 = fog-1 and its edges, ...)
  d1: {fogs: [fog-1]}              # a domain = some fogs plus all their edges
  d2: {fogs: [fog-2]}
apps:
  - name: app1                     # [a-z0-9-]+; namespace = app-<name>
    type: ubench                   # ubench | qos-app | container (onco: branch `onco`)
    domain: d1                     # the domain whose agent manages this app
    spec: apps/ubench/examples/chain-3.yaml   # type-specific (ubench: service graph; container: components)
    qos:                           # see section 2
      kind: simple
      slo_ms: 300
    load: {profile: onoff-long, seed: 1, scale: 1.0}   # loadgen/profiles/<profile>.json
agents:
  policy: reactive                 # policy of every domain agent: passive | reactive | proactive
                                   # (any file in agent/policies/; older ones in policies/legacy/)
  params: {}                       # policy params
  arm_params:                      # optional: params of one arm, merged over params
    proactive: {model: ml/models/tree-chain-h30.pkl, p_min: 0.7}
  env: {}                          # optional: extra environment of every agent pod
  per_app:                         # optional, per app: priority (lower moves first when several
    app1: {priority: 1, params: {qos_min: 0.9}}   # apps of one agent want a move) and params over `params`
  cloud_agent: true                # one monitor-only agent per cloud node (offers it)
arms: [none, reactive]             # none = no agents; cloud = migrable components on cloud-1, no agents;
                                   # reactive = agents.policy; any other name = that policy (e.g. proactive);
                                   # <arm>-isolated = no peers: each agent uses only its own domain's nodes;
                                   # <arm>-central = no Contract Net: one agent uses every node (all apps in one domain)
seeds: [1]
```

Node names follow the existing convention: edges are numbered across fogs in
order (fog-1's edges first): with the example, edge-1 and edge-2 hang from fog-1,
edge-3 from fog-2. Every node keeps the `continuum/*` labels.

Validation (`macon topology` and every command): 2 to 16 workers, memory
ceilings within `ram_budget_mb` (each node's own `memory_mb`; defaults edge 1024,
fog 2048, cloud 4096 MB), every fog in at most one domain (fogs not listed in any domain get their own domain), app
domains exist, app names unique.

Details fixed by the implementation (`macon/scenario.py`):

- Fogs are named `fog-1` ... `fog-N` without gaps (any order in the file); a fog may
  have `edges: 0`. A fog not listed in any domain gets the domain `d<i>` (fog-i);
  if that name is already used by another domain, the scenario is rejected.
- Defaults: `clouds: 0`, `domains` one per fog, `load: {profile: ramp, seed: 1,
  scale: 1.0}` (the profile must exist), `agents: {policy: passive, params: {},
  cloud_agent: true}`, `arms: [reactive]`, `seeds: [1]`. `policy` is `passive` or a
  file in `agent/policies/` (e.g. `proactive`, which needs `params.model`).
- Unknown keys are errors (typos do not pass silently). App names: at most 59
  characters (namespace `app-<name>`); scenario names: at most 40.
- Composite QoS: `latency` needs `slo_ms`; the weights are normalised in the
  resolved scenario.
- Invalid scenario: message on stderr, exit code 2.

### Node and link profiles

Every value is optional and merged over the defaults in `macon/infra/defaults.py`
(`TIER_PROFILES`, `LINK_PROFILES`, formerly the defaults of `infra/variables.tf`); a node's own values win over its tier's.
Heterogeneity inside a tier is the point: `scenarios/hetero.yaml` has a bigger
fog-1, a faster edge-2, a smaller cloud VM, shorter edge-fog links and a slow
edge-cloud WAN.

| Where | Keys | Rules |
|---|---|---|
| `topology.tier_profiles.<edge\|fog\|cloud>` | `profile`, `cpus`, `memory_mb` | `cpus` > 0 (Docker `--cpus`, fractions allowed); `memory_mb` integer >= 64; `profile` [a-z0-9-]+ (node label `continuum/profile`) |
| `topology.link_profiles.<relation>` | `rtt_ms`, `jitter_ms`, `loss_pct`, `rate_mbit` | relation one of edge-fog-same, edge-fog-other, edge-edge-same, edge-edge-other, fog-fog, cloud-fog, cloud-edge, cloud-cloud; numbers >= 0, `loss_pct` <= 100, `rate_mbit` 0 = no limit |
| `topology.fogs.<fog>` | `edges` plus `profile`, `cpus`, `memory_mb` | same rules as a tier |
| `topology.nodes.<node>` | `profile`, `cpus`, `memory_mb` | the node must exist (edge-N, fog-N, cloud-N of this topology); a field set in both `fogs.<fog>` and `nodes.<fog>` is an error |

A profile name means one CPU quota: two nodes with the same `profile` and
different `cpus` are rejected (give the faster one its own name, e.g. `rpi5`),
because the agents size a node by its profile label. `topology.capacity_cores(sc)`
returns that `{profile: cpus}` table.

Unknown keys and bad types fail like every other scenario error.

### Resolved scenario (what the plug-ins receive)

`macon.scenario.load(path)` returns plain dicts:

```
{"name": "example",
 "topology": {"ram_budget_mb": 13000,
              "tier_profiles": {"edge": {"profile", "cpus", "memory_mb"}, "fog": {...}, "cloud": {...}},
              "link_profiles": {"edge-fog-same": {"rtt_ms", "jitter_ms", "loss_pct", "rate_mbit"}, ...}},
                                                  # effective values: every tier and relation filled
 "nodes": [{"name": "edge-1", "tier": "edge", "parent": "fog-1", "domain": "d1",          # edges first
            "profile": "rpi", "cpus": 1, "memory_mb": 1024}, ...,                        # effective per node
           {"name": "fog-1", "tier": "fog", "parent": None, "domain": "d1", ...}, ...,
           {"name": "cloud-1", "tier": "cloud", "parent": None, "domain": None, ...}],
 "infra": {"backend": "k3d", "cluster_name": "continuum", "docker_network": "macon_default",
           "kubeconfig": "<repo>/infra/.generated/kubeconfig-continuum.yaml",
           "collector": "host.k3d.internal:4317", "prometheus_url": "http://localhost:9090"},
 "images": {"source": "local"},                   # or {"source": "registry", "registry": "ghcr.io/..."}
 "domains": {"d1": {"fogs": ["fog-1"], "nodes": ["fog-1", "edge-1", "edge-2"]}, ...},
 "clouds": ["cloud-1"],
 "apps": [{"name", "type", "domain", "namespace": "app-<name>", "spec", "qos", "load", "params": {}}],
 "agents": {"policy", "params", "cloud_agent", "arm_params"?, "env"?, "per_app"?},
 "arms": [...], "seeds": [...],
 "path": "<absolute path of the scenario file>"}
```

`nodes` is in worker order: `nodes[i]` is the k3d container `k3d-continuum-agent-i`.
`spec` is passed through untouched (paths are relative to the repo root).

### Cluster (infra backends)

The optional `infra:` block says where the plane under test runs. `macon/infra/`
has one module per backend (`backend(name)` in `macon/infra/__init__.py`), each
with `plan(scenario) -> [changes]` (no side effects), `up(scenario, yes) ->
kubeconfig path`, `down(scenario)` and `status(scenario) -> dict`; the
measurement layer (one OTel agent DaemonSet per logical node, the netprobe
DaemonSet, their namespace and RBAC) is shared: `macon/infra/incluster.py`.

```yaml
infra: {backend: k3d}            # default: the emulated continuum on k3d
# optional k3d keys: cluster_name (default continuum), docker_network (macon_default),
#   collector (host.k3d.internal:4317), prometheus_url (http://localhost:9090)
infra:                           # a cluster you already have
  backend: existing
  kubeconfig: ~/.kube/lab.yaml   # required; relative paths are from the repo root
  collector: 10.0.0.5:4317       # required: OTLP endpoint the node agents export to
  prometheus_url: http://10.0.0.5:9090   # optional (default http://localhost:9090)
  label_nodes: false             # optional (default false): let macon set the continuum/* labels
  nodes: {edge-1: pi-a, fog-1: nuc-1, cloud-1: vm-1}   # only with label_nodes: true, one entry per node
  emulate_latency: false         # optional: netem per link from the link profiles (NET_ADMIN DaemonSet)
```

**existing backend** (`macon/infra/existing.py`; beginner guide:
[`docs/guide/04-cloud.md`](guide/04-cloud.md)): no cluster is created and no CPU
limits are set. `up` finds the scenario's nodes by their `continuum/name` label
(or labels the mapped `nodes`, recording what it added so `down` removes only
that), stops on a tier or parent mismatch, then applies the measurement layer with
the given `collector`. The agents reach the management plane at the host part of
`collector` (XMPP 5222, Prometheus 9090, OTLP 4317), and the OTel attribute
`continuum.type` is `real` instead of `sim`. Run `macon` on the management machine:
the XMPP accounts are registered with `docker exec` on ejabberd. Images come from
a registry (`images.source: registry`, the default for this backend; see "Images"
below).

The resolved scenario always carries `infra` with every default filled, plus
`kubeconfig` for k3d (`infra/.generated/kubeconfig-<cluster_name>.yaml`).
Unknown keys, a missing `kubeconfig` / `collector` for `existing`, or a
`collector` that is not `<host>:<port>` are errors.

**k3d backend** (`macon/infra/k3d.py`, what `infra/main.tf` did): a k3d cluster
`<cluster_name>` with 1 tainted server (CoreDNS, metrics-server and
local-path-provisioner pinned to it) and one agent per node in worker order
(`nodes[i]` = container `k3d-<cluster_name>-agent-i`), labels `continuum/*`,
CPU / memory limits with `docker update` on the node containers, tc netem per
link inside each node's network namespace (prio qdisc, one band per peer, delay
`rtt_ms / 2` per direction, jitter, loss, rate), the `netprobe:dev` image built
and imported (with `images.source: local`, the default), and the measurement layer. It is incremental: `plan` compares the
scenario with the live cluster (k3d containers, node labels, `docker inspect`
limits, `tc` rules, `kubectl diff` of the measurement layer) and with
`infra/.generated/state-<cluster_name>.json` (last apply: cluster id, netprobe
build inputs), and `up` does only what differs:

| Change | What `up` does |
|---|---|
| nothing | nothing (`no changes`) |
| tier / per-node `cpus`, `memory_mb` | `docker update` of those node containers |
| `profile` (or parent) | relabel those nodes |
| `link_profiles`, or tc rules lost / peer IPs changed (Docker restart) | re-apply netem on the affected nodes |
| `k8s/base/*` manifests | re-apply the measurement layer |
| `tools/netprobe/*` (or no state record, e.g. a cluster created by Terraform) | rebuild + import netprobe, restart its pods |
| number of nodes, node names or Docker network | **recreate** the cluster (only with `--yes`; apps on it are lost) |
| containers stopped | `k3d cluster start`, then plan again |

A cluster created by the old Terraform code (v0.8 and earlier) is adopted as is:
the only pending change is one netprobe rebuild (no state record yet). Checked on
the 7-node continuum (2026-12-12): no recreation, then `make verify` 35/0. The
old `infra/terraform.tfstate` and `infra/.terraform/` can be deleted.

`macon infra up|down|plan|status|netem|topology` drives the cluster alone, from a
scenario file or from the make counts (`--fog N --edge-per-fog N --cloud N
[--ram-budget-mb N]`, built with `scenario.from_counts`, same rules as the old
Terraform variables); `--cluster-name` overrides the k3d cluster name. `make
cluster-up|cluster-down|cluster-plan|topology|netem-reapply` call it with `FOG`,
`EDGE_PER_FOG`, `CLOUD`, `RAM_BUDGET_MB`. `macon infra netem` (`make
netem-reapply`, `DRY_RUN=1` to only report) re-applies the tc rules where they
are missing or differ and refuses when anything else differs (wrong topology).

`macon up` asks the scenario's backend for its plan and calls `up` only when it
is not empty, and only with `--yes`; `macon plan` prints that plan. Keep using
the same scenario afterwards: a plain `make cluster-up` would change the cluster
back to the counts and the design defaults.

`macon verify <scenario>` runs `make verify` with the scenario's counts plus
`DESIGN_LINKS_JSON` (design RTT per relation) and `DESIGN_NODES_JSON` (expected
workers: tier, parent, cpus, memory_mb), so the node counts, parents, container
limits and the measured link latency are checked against the scenario's own
values (`--dry-run` prints them). Without those variables `make verify` keeps
its built-in defaults (the `macon/infra/defaults.py` values).

### Images

Where the container images come from is decided in one place, `macon/images.py`,
from the optional `images:` block:

```yaml
images:
  source: registry          # local (default for backend k3d) | registry (default for existing)
  registry: ghcr.io/you     # only with registry; default: the prefix of macon/images.lock.yaml
```

| | `source: local` | `source: registry` |
|---|---|---|
| Built-in images (agent, netprobe, qos-app, ubench) | `docker build` + `k3d image import` of the local tag (`macon-agent:dev`, `netprobe:dev`, ...), `imagePullPolicy: Never` (agent: `IfNotPresent`) | nothing built; `<registry>/macon-<name>@<digest>` from `macon/images.lock.yaml`, `imagePullPolicy: IfNotPresent` |
| `type: container`, component with `image:` only | used as given | used as given |
| `type: container`, component with `build:` | build + import of the local tag | `<repository>@<digest>` from `<spec>.lock.yaml` next to the app spec (written by `macon images push`) |

`local` needs backend k3d. With `registry`, a lock entry whose digest is still
empty falls back to `<repository>:<tag>` (`:latest` without a tag) and prints a
`[warn]`: such runs are not reproducible. A `registry` other than the lock's
prefix keeps the lock's digests (a digest is content-addressed, so a copy made
with `docker buildx imagetools create --tag <registry>/macon-<name>:<tag>
ghcr.io/marcolo-30/macon-<name>@<digest>` has the same one).

**Built-in images.** `macon/images.lock.yaml` lists each image (`repository`,
`tag`, `digest`, and the local build: `local`, `context`, `dockerfile`).
`.github/workflows/images.yml` builds them for `linux/amd64` and `linux/arm64`
on every `v*` tag (or by hand, `workflow_dispatch` with a tag) and pushes
`ghcr.io/<owner>/macon-<name>:<tag>` (plus `:latest` on tags); its job summary
lists every `name@sha256:...`. Then, read-only against the registry:

```bash
python3 -m macon images lock v0.10.0       # docker buildx imagetools inspect per image; --dry-run
git commit macon/images.lock.yaml          # the digests the scenarios will use
python3 -m macon images list scenarios/x.yaml   # the reference and pull policy each image gets
```

`images lock` writes only when every image resolves to a `sha256:` digest.
Digests are never typed by hand.

**Your own `build:` images** (`type: container`): with your own `docker login`,

```bash
python3 -m macon images push scenarios/x.yaml --registry ghcr.io/you \
    [--platform linux/amd64,linux/arm64] [--tag T] [--dry-run]
```

runs `docker buildx build --push` per distinct `build:` image of the scenario's
container apps (to `<registry>/<image name>:<tag>`, default tag the git short
SHA) and writes the resulting digests to `<spec>.lock.yaml` next to the app spec
(`<scenario>.lock.yaml` for an inline spec). Commit that file with the scenario.
`macon up` fails with the command to run when a `build:` image has no entry
there.

## 2. Application QoS contract

Every application exposes, through OpenTelemetry (exported to the OTel agent of
its node, like the existing apps), one gauge:

| Metric (Prometheus name) | Labels | Value |
|---|---|---|
| `app_qos` | `app`, `domain` (plus the usual `continuum_node`, ...) | 0..1, higher is better; computed by the app over the last 30 s |

- `kind: simple`: fraction of requests whose end-to-end latency is within `slo_ms`
  (requests that failed count as outside).
- `kind: composite`: weighted sum of terms, each in 0..1:
  ```yaml
  qos:
    kind: composite
    terms:
      - {metric: latency, slo_ms: 300, weight: 0.6}     # fraction within the SLO
      - {metric: throughput, weight: 0.3}               # completed / offered
      - {metric: errors, weight: 0.1}                   # 1 - error ratio
  ```
  Weights are normalised to sum 1.

Two more series let a policy measure the load where it enters, so a saturated
node does not hide it: `app_arrivals_total{app}` (counter, requests that reached
the entry service, counted on arrival) and `app_stage_duration_seconds{app,
component}` (histogram, time in each component without the downstream wait). The
app conf gives each component's CPU seconds per request (`cpu_s`), so a policy
can ask for its demand as `rate(app_arrivals_total{app="{app}"}[30s]) * {cpu_s}`.

The app also exposes, per migrable component, its offered load in cores
(`app_offered_cores{app, component}`) and its CPU use (`app_component_cpu_cores`
can come from kubelet: `k8s_pod_cpu_utilization_ratio` of the component's pod).
The scenario tooling writes, per app, the agent's metrics file with these queries
(`app_qos`, `offered_cores` as the 5-min peak, `own_cpu_cores`), so the agent
never knows which application it manages.

Each app type declares its components for the agent (`app.conf` format of
`agent/app-onco.conf`): deployment, migrable, allowed tiers, peers, state size.

### Plug-ins (how `macon` calls the apps and the agents)

- `macon/apps/<type>.py` (`qos-app` -> `qos_app.py`): `render(app, scenario) ->
  list[str]` (k8s YAML), `agent_conf(app, scenario) -> dict` (app.conf),
  `metrics_conf(app, scenario) -> dict`; optional `build()` (image build + `k3d image
  import`; `build_app(app, scenario)` instead when the images depend on the app), `load_job(app, scenario, seed, run_id) -> list[str]` (its `Job` objects
  are waited for), `reset(app, scenario, run_id)` (default: re-apply `render` and
  `rollout restart` its Deployments) and `collect(app, scenario, run_id, outdir)`.
- `macon/agents.py`: `render(scenario, arm, run_id) -> list[str]`, optional
  `build()` and `collect(scenario, run_id, outdir)`. `macon` deletes the rendered
  objects after each run (except `Namespace` objects). Object names must not
  depend on `run_id` or `arm`, so the objects of an interrupted run are found and
  removed before the next one. `macon.plugins.app_confs(scenario)` returns each
  app's `app_conf` and `metrics_conf`.
- `macon` creates the namespace `app-<name>` (labels `macon/scenario`,
  `macon/app`, `macon/domain`) before applying `render`. A missing plug-in is
  reported and skipped. `Secret` objects are never copied into `results/`.

## 3. Agents

- One agent per domain, plus one monitor-only agent per cloud node when
  `cloud_agent: true`. Agents run **as pods in the cluster** (namespace
  `macon-agents`), each on a fog node of its domain (cloud agents on their cloud).
- XMPP server: the existing ejabberd, reachable from pods at the host part of
  `infra.collector` (`host.k3d.internal` on the emulator).
  Accounts `agent_<domain>`, `agent_cloud_<n>` (dashes -> underscores), with a
  random password per render stored only in the Secret `macon-agents-xmpp` and
  registered with `ejabberdctl` (in-band registration is limited to one per source
  IP every 10 minutes, so it is not relied on).
- Generated per agent (`macon/agents.py`): Deployment `agent-<domain>` /
  `agent-<cloud>` pinned to the domain's first fog / the cloud node; ConfigMap
  `agent-<x>-conf`; `PEERS` = all other agents; `OFFER_NODES` = nodes of its
  domain (cloud agent: its cloud node); app.conf and metrics.conf from
  `macon/apps/<type>.py` (`agent_conf`, `metrics_conf`; node CPU and link RTT
  queries are added unless the app defines them), policy.conf from `agents`
  (cloud agents and the arm `passive` are always passive).
- A domain agent manages **every app of its domain**. With one app the ConfigMap
  holds `app.conf`, `metrics.conf` and `policy.conf` (as in v0.7; `per_app` params
  of that app go into policy.conf). With several it holds `apps.conf` (the index:
  name, namespace, `priority` and `params` from `agents.per_app`),
  `app-<app>.conf` and `metrics-<app>.conf` per app, and `policy.conf`; the pod
  gets `APPS_CONF=apps.conf`. Every app has its own policy object (same policy,
  its params over `agents.params`); the agent monitors all of them every cycle
  and runs at most one migration at a time: lowest `priority` first, then the
  worst QoS, then scenario order (`agent/README.md`, "Several apps").
- Permissions: one ServiceAccount per agent (in-cluster auth); ClusterRole
  get/list nodes and pods; in the namespace of each managed app, get/list/watch
  Deployments and patch only the migrable ones.
- Events: one `MACON_EVENT <json>` line per event on stdout; `collect` writes
  `results/<run>/agent-<x>/events.jsonl` and `agent.log` from the pod logs.
- The agent does not assume the testbed: node label keys (`continuum/name`,
  `continuum/tier`, `continuum/parent`), the metric source and the actuator
  (patch the Deployment's nodeSelector) are configurable, with the testbed's
  values as defaults (`agent/README.md`, Environment).

## 4. Applications catalogue

| type | What | QoS |
|---|---|---|
| `ubench` | Microservice graph inspired by µBench (Detti et al.): each service runs an internal job (CPU, memory, I/O or sleep), then calls its downstream services in sequence or in parallel; state size and migrable flag per service. Load with k6 (open model, existing profiles). | simple or composite |
| `qos-app` | The v0.3 single-service app | simple |
| `container` | Bring your own app: any images (pinned by digest, or a `build` directory: local build, or `macon images push` with `images.source: registry`), one Deployment + Service per declared component; no Python plug-in. The components export the contract metrics (`apps/sdk/README.md`; Python SDK `apps/sdk/python`). Example `apps/examples/hello.yaml`, scenario `byoa-hello` | simple, graded or composite (computed by the app) |
| `onco` | The v0.5 oncology pipeline (MQTT). Its scenario plug-in is on branch `onco` (application-specific work is kept there); `main` keeps the v0.5 compose setup (`apps/onco-pipeline/`) | composite (`onco_app_qos`, exposed as `app_qos`) |

### `type: container`

`spec` is a YAML file (relative to the repo) or an inline mapping:

```yaml
components:                          # one Deployment + Service per component, namespace app-<name>
  front: {image: registry/front@sha256:..., port: 8080, entry: true, calls: [back], cpu_ms: 3}
  back:  {build: apps/examples/back, migrable: true, tiers: [fog, cloud], tier: edge,
          state_mib: 64, cpu_ms: 30, env: {K: v}, args: [...], resources: {...}, health: /health}
load: {path: /work, method: GET}     # the entry endpoint k6 hits (body, content_type optional)
```

Exactly one `entry` (implicit with a single component); `calls` only gives the
agent's peers; `cpu_ms` becomes the app conf's `cpu_s` (demand = arrivals x
cpu_s). Pods get the OTLP endpoint of their node, the resource attributes `app`,
`domain`, `component` and `MACON_*` / `QOS_SPEC` variables; the metrics conf has
the same entries as `ubench`, so `reactive` and `proactive` work unchanged. Full
format and the contract for non-Python apps: `apps/sdk/README.md`.

## 5. Usage

```bash
pip install -r macon/requirements.txt          # PyYAML (already there if the agent deps are installed)
python3 -m macon validate scenarios/uneven.yaml [--live]   # --live: the QoS contract in Prometheus
python3 -m macon topology scenarios/uneven.yaml
python3 -m macon plan     scenarios/uneven.yaml   # what the infra backend would change (applies nothing)
python3 -m macon infra up|down|plan|status|netem|topology scenarios/uneven.yaml   # the cluster alone
python3 -m macon infra plan --fog 2 --edge-per-fog 2 --cloud 1 --ram-budget-mb 13000   # from make counts
python3 -m macon verify   scenarios/uneven.yaml [--dry-run]   # make verify against the scenario's design values
python3 -m macon up       scenarios/uneven.yaml [--yes] [--dry-run] [--no-build] [--arm reactive]
python3 -m macon run      scenarios/uneven.yaml [--allow-dirty] [--post-s 60] [--settle-s 30] [--dry-run]
python3 -m macon down     scenarios/uneven.yaml [--cluster --yes]
python3 -m unittest discover -s macon/tests -t .
```

Make wrappers: `make scenario-topology|scenario-up|scenario-run|scenario-down
SCENARIO=scenarios/<name>.yaml [ARGS=...]`. Bundled scenarios:

| Scenario | What |
|---|---|
| `example`, `uneven`, `edge-fog-only` (no cloud), `one-domain-two-fogs` | topology examples |
| `current-7` | the default 7-worker cluster (`macon up` leaves it untouched) |
| `hetero` | the same hierarchy with heterogeneous nodes and links (per-node cpus / memory / profile, tier and link overrides) |
| `e2e-ubench` | first end-to-end check: µBench `chain-3`, arms `none` and `reactive` |
| `byoa-hello` | bring your own app: `type: container` with the SDK example `apps/examples/hello`, arms `none` and `reactive` |
| `ub-data` | runs without agents, seeds 1-10: training data of the proactive model |
| `ub-4arms` | the v0.7 comparison: `none`, `cloud`, `reactive`, `proactive` x seeds 11-20 (`docs/results/ub-4arms/`) |
| `cnp-ablation` | Contract Net ablation: `two-apps` (two apps competing for fog-1) with `none`, `reactive`, `reactive-isolated`, `reactive-central` x seeds 1-10 |
| `hetero-n10` | `hetero` with `none`, `reactive` x seeds 1-10 |
| `dash-check*` | short checks of a policy or a dashboard (one seed) |

Arms: `none` (no agents), `cloud` (every migrable component patched to the first
cloud node before the load, no agents), `reactive` (= `agents.policy`) and any
other name, which is the policy file of that name (e.g. `proactive`). The arm
order rotates one step per seed, so no arm always runs first.

`macon run`, per arm x seed (run id `<scenario>-<arm>-s<seed>`; it refuses to
overwrite existing results or to run with uncommitted changes): delete leftover
agents, reset the apps, wait `--settle-s`, deploy the agents of the arm (`none` =
no agents), apply every app's `load_job` and wait for its Jobs, wait `--post-s`,
collect, delete the agents. `results/<run-id>/`: `manifest.json` (run id, arm,
seed, policy, params, git SHA and dirty flag, times `start`, `agents_ready`,
`load_start`, `load_end`, `end`, job states, status), `scenario.yaml` (copy),
`scenario.json` (resolved), `apps/<app>/{app.conf,metrics.conf}`, `agents.yaml`,
`load.yaml`, `load-<job>.log`, plus whatever the plug-ins' `collect` write.
The manifest also records `health`: whether the testbed stalled during the load
(host sleep, VM freeze), from the network probes' sample rate (`macon/health.py`).

`macon report` reads the runs back from Prometheus (QoS levels, worst p95,
migrations and pause, core-seconds per tier and cost) and writes
`results/<scenario>-report/` (`summary.md`, `runs.csv`, `runs.json`): medians per
arm and, for each pair of arms, the exact Wilcoxon signed-rank test paired by
seed. A run during which the testbed stalled drops its seed from every arm
(`--keep-stalled` keeps it).
`MACON_RESULTS_DIR` overrides `results/`; an exported `KUBECONFIG` overrides the
generated one.
