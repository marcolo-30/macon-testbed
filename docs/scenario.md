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
    proactive: {model: ml/models/tree-ub1-h30.pkl, p_min: 0.7}
  env: {}                          # optional: extra environment of every agent pod
  cloud_agent: true                # one monitor-only agent per cloud node (offers it)
arms: [none, reactive]             # none = no agents; cloud = migrable components on cloud-1, no agents;
                                   # reactive = agents.policy; any other name = that policy (e.g. proactive)
seeds: [1]
```

Node names follow the existing convention: edges are numbered across fogs in
order (fog-1's edges first): with the example, edge-1 and edge-2 hang from fog-1,
edge-3 from fog-2. Every node keeps the `continuum/*` labels.

Validation (`macon topology` and every command): 2 to 16 workers, memory
ceilings within `ram_budget_mb` (edge 1024, fog 2048, cloud 4096 MB), every fog in
at most one domain (fogs not listed in any domain get their own domain), app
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

### Resolved scenario (what the plug-ins receive)

`macon.scenario.load(path)` returns plain dicts:

```
{"name": "example",
 "topology": {"ram_budget_mb": 13000},
 "nodes": [{"name": "edge-1", "tier": "edge", "parent": "fog-1", "domain": "d1"}, ...,   # edges first
           {"name": "fog-1", "tier": "fog", "parent": None, "domain": "d1"}, ...,
           {"name": "cloud-1", "tier": "cloud", "parent": None, "domain": None}],
 "domains": {"d1": {"fogs": ["fog-1"], "nodes": ["fog-1", "edge-1", "edge-2"]}, ...},
 "clouds": ["cloud-1"],
 "apps": [{"name", "type", "domain", "namespace": "app-<name>", "spec", "qos", "load", "params": {}}],
 "agents": {"policy", "params", "cloud_agent", "arm_params"?, "env"?},
 "arms": [...], "seeds": [...],
 "path": "<absolute path of the scenario file>"}
```

`nodes` is in worker order: `nodes[i]` is the k3d container `k3d-continuum-agent-i`.
`spec` is passed through untouched (paths are relative to the repo root).

### Cluster (Terraform inputs)

The tier and link profiles are read from the defaults in `infra/variables.tf`.
A uniform hierarchy (every fog with the same number >= 1 of edges) maps to the
counts only (`FOG`, `EDGE_PER_FOG`, `CLOUD`, `RAM_BUDGET_MB`), exactly like a hand
typed `make cluster-up`; any other topology adds the explicit `workers` list
(`TF_VAR_workers`, same order and fields as the generated one; links are still
generated from `link_profiles`). `macon tfvars` prints them; `macon plan` runs
`terraform plan` with them. `macon up` compares the live node labels with the
scenario and only calls `make cluster-up` when they differ, and only with `--yes`.
Keep using the same scenario afterwards: a plain `make cluster-up` with other
counts would change the cluster back.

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
- XMPP server: the existing ejabberd (reachable from pods at `host.k3d.internal`).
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
- Permissions: one ServiceAccount per agent (in-cluster auth); ClusterRole
  get/list nodes and pods; in the managed app's namespace, get/list/watch
  Deployments and patch only the migrable ones.
- Events: one `MACON_EVENT <json>` line per event on stdout; `collect` writes
  `results/<run>/agent-<x>/events.jsonl` and `agent.log` from the pod logs.
- An agent manages one app: a domain with several apps gets an agent for the
  first one (warning).
- The agent does not assume the testbed: node label keys (`continuum/name`,
  `continuum/tier`, `continuum/parent`), the metric source and the actuator
  (patch the Deployment's nodeSelector) are configurable, with the testbed's
  values as defaults (`agent/README.md`, Environment).

## 4. Applications catalogue

| type | What | QoS |
|---|---|---|
| `ubench` | Microservice graph inspired by µBench (Detti et al.): each service runs an internal job (CPU, memory, I/O or sleep), then calls its downstream services in sequence or in parallel; state size and migrable flag per service. Load with k6 (open model, existing profiles). | simple or composite |
| `qos-app` | The v0.3 single-service app | simple |
| `container` | Bring your own app: any images (pinned by digest, or a local `build`), one Deployment + Service per declared component; no Python plug-in. The components export the contract metrics (`apps/sdk/README.md`; Python SDK `apps/sdk/python`). Example `apps/examples/hello.yaml`, scenario `byoa-hello` | simple, graded or composite (computed by the app) |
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
python3 -m macon validate scenarios/uneven.yaml
python3 -m macon topology scenarios/uneven.yaml
python3 -m macon tfvars   scenarios/uneven.yaml   # TF_VAR_* (or --format json)
python3 -m macon plan     scenarios/uneven.yaml   # terraform plan of infra/ (applies nothing)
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
| `e2e-ubench` | first end-to-end check: µBench `chain-3`, arms `none` and `reactive` |
| `byoa-hello` | bring your own app: `type: container` with the SDK example `apps/examples/hello`, arms `none` and `reactive` |
| `ub-data` | runs without agents, seeds 1-10: training data of the proactive model |
| `ub-4arms` | the v0.7 comparison: `none`, `cloud`, `reactive`, `proactive` x seeds 11-20 (`docs/results/ub-4arms/`) |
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
