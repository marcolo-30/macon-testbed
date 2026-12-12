# ubench: microservice graph benchmark

A microservice application defined by a service graph, inspired by µBench
(Detti et al., IEEE TPDS 2023): one image (`ubench:dev`), every service of the
graph runs it with a different `SERVICE`. It is the general application of the
v0.7 experiments (`scenarios/ub-4arms.yaml`). A scenario app of `type: ubench`
points `spec` at a graph; `macon/apps/ubench.py` renders one Deployment and one
Service per service and mounts the graph (with the scenario's `qos` block) from
a ConfigMap.

On `GET /work` a service runs its internal job(s), then calls its downstream
services in sequence or in parallel, and answers (`502` if a job or a call
failed). The entry service measures end-to-end latency and computes the
application QoS (`app_qos`, docs/scenario.md section 2) over the last 30 s.

## Graph format

```yaml
name: chain-3
entry: gateway                 # optional; default: the first service
qos: {kind: simple, slo_ms: 300}   # default; a scenario replaces it with the app's qos
defaults: {workers: 4}         # optional; merged into every service
services:
  gateway:
    job: {type: cpu, ms: 3}    # one job or a list, run in order
    calls: [logic]             # downstream services (default: none)
    mode: sequential           # sequential (default) | parallel
    response_kib: 2            # response size (default 0)
  logic:
    job: {type: cpu, ms: 30}
    calls: [store]
    state_mib: 64              # in-memory state, kept for the pod's life (default 0)
    restore_ms_per_mib: 10     # start-up delay per MiB of state (state transfer); default 0
    migrable: true             # the agent may move it (default false)
    priority: 1                # optional: with several migrable services, the agent moves the lowest first
    tiers: [edge, fog, cloud]  # allowed tiers when moving (default: all)
    tier: edge                 # initial placement (or node: edge-2)
  store:
    job: [{type: io, kib: 64}, {type: cpu, ms: 5}]
```

| Job | Parameters | What it does |
|---|---|---|
| `cpu` | `ms` | burns `ms` of CPU time (Leibniz series for pi), so a CPU quota slows it down |
| `memory` | `mib` | allocates and touches `mib` MiB, then frees it |
| `io` | `kib`, `sync` (optional) | writes `kib` KiB to a temporary file (fsync if `sync`), reads it back |
| `sleep` | `ms` | waits `ms` (no CPU) |

Other per-service keys: `workers` (processes that run the jobs, default 4) and
`timeout_s` (downstream calls, default 30). The graph must be acyclic and every
service reachable from the entry. Initial placement without `tier`/`node`: the
entry on the domain's first edge, the others on the domain's first fog.

Examples: `examples/chain-3.yaml` (gateway -> logic -> store),
`examples/fanout.yaml` (three workers in parallel, composite QoS),
`examples/mixed.yaml` (CPU-, memory- and I/O-heavy services, one stateful).

## Metrics (OTLP to the node's OTel agent)

Resource attributes `app`, `domain`, `component` (= service) become labels.

| Prometheus name | Where | What |
|---|---|---|
| `app_qos` | entry | QoS 0..1 over the last 30 s (contract) |
| `app_qos_term{term}` | entry | each term of the QoS |
| `app_offered_cores` | every service | arrivals per second x mean CPU seconds of its job(s) |
| `app_arrivals_total` | entry | requests that reached the entry, counted on arrival (contract: the load where it enters) |
| `app_stage_duration_seconds` | every service | the same as `ubench_stage_duration_seconds`, under the contract's name |
| `ubench_stage_duration_seconds` | every service | time per request in the service, without the downstream wait |
| `ubench_e2e_duration_seconds{status}` | entry | end-to-end latency |
| `ubench_requests_total{status}` | every service | requests served (ok, error) |
| `ubench_state_bytes` | every service | in-memory state |

`app_offered_cores` counts the arrivals *at that service*: when an upstream
service on the same saturated node throttles the flow, a downstream service sees
less than the client offers (chain-3 test: 0.80 cores peak for `logic` at
40 req/s offered, against 1.2 nominal).
