# Scenarios (v0.7.0): shared contract

One scenario file describes an experiment: the continuum topology, the domains
(groups of nodes, each with its own agent), the applications, the agents and the
arms to compare. Three commands read the same file, so they never disagree:

```bash
macon topology scenarios/example.yaml   # preview nodes, links, domains, RAM (applies nothing)
macon up       scenarios/example.yaml   # cluster + apps + agents
macon run      scenarios/example.yaml   # every arm x seed, results in results/<scenario>-<arm>-s<seed>/
macon down     scenarios/example.yaml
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
    type: ubench                   # ubench | qos-app | onco
    domain: d1                     # the domain whose agent manages this app
    spec: apps/ubench/examples/chain-3.yaml   # type-specific (ubench: service graph)
    qos:                           # see section 2
      kind: simple
      slo_ms: 300
    load: {profile: onoff-long, seed: 1, scale: 1.0}   # loadgen/profiles/<profile>.json
agents:
  policy: qos_cnp                  # policy of every domain agent: passive | qos_threshold | qos_cnp
  params: {}                       # policy params
  cloud_agent: true                # one monitor-only agent per cloud node (offers it)
arms: [none, reactive]             # none = no agents; reactive = agents.policy; proactive = v0.8
seeds: [1]
```

Node names follow the existing convention: edges are numbered across fogs in
order (fog-1's edges first): with the example, edge-1 and edge-2 hang from fog-1,
edge-3 from fog-2. Every node keeps the `continuum/*` labels.

Validation (`macon topology` and every command): 2 to 16 workers, memory
ceilings within `ram_budget_mb` (edge 1024, fog 2048, cloud 4096 MB), every fog in
at most one domain (fogs not listed in any domain get their own domain), app
domains exist, app names unique.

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

The app also exposes, per migrable component, its offered load in cores
(`app_offered_cores{app, component}`) and its CPU use (`app_component_cpu_cores`
can come from kubelet: `k8s_pod_cpu_utilization_ratio` of the component's pod).
The scenario tooling writes, per app, the agent's metrics file with these queries
(`app_qos`, `offered_cores` as the 5-min peak, `own_cpu_cores`), so the agent
never knows which application it manages.

Each app type declares its components for the agent (`app.conf` format of
`agent/app-onco.conf`): deployment, migrable, allowed tiers, peers, state size.

## 3. Agents

- One agent per domain, plus one monitor-only agent per cloud node when
  `cloud_agent: true`. Agents run **as pods in the cluster** (namespace
  `macon-agents`), each on a fog node of its domain (cloud agents on their cloud).
- XMPP server: the existing ejabberd (reachable from pods at `host.k3d.internal`).
  Accounts `agent_<domain>`, `agent_cloud_<n>`.
- Generated per agent: `PEERS` = all other agents; `OFFER_NODES` = nodes of its
  domain (cloud agent: its cloud node); app.conf, metrics.conf and policy.conf from
  the scenario.
- The agent must not assume the testbed: node label keys (`continuum/name`,
  `continuum/tier`, `continuum/parent`), the metric source and the actuator
  (patch the Deployment's nodeSelector) are configurable, with today's values as
  defaults.

## 4. Applications catalogue

| type | What | QoS |
|---|---|---|
| `ubench` | Microservice graph inspired by µBench (Detti et al.): each service runs an internal job (CPU, memory, I/O or sleep), then calls its downstream services in sequence or in parallel; state size and migrable flag per service. Load with k6 (open model, existing profiles). | simple or composite |
| `qos-app` | The v0.3 single-service app | simple |
| `onco` | The v0.5 oncology pipeline (MQTT) | composite (existing `onco_app_qos`, exposed as `app_qos`) |
