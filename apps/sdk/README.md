# Bring your own app: the MACON application contract and SDK

A scenario app of `type: container` (`macon/apps/container.py`) runs any
container images as the components of an application, without writing a Python
plug-in. The agents manage it like the bundled µBench app as long as the
components export a few OpenTelemetry metrics: the **application contract**
(`docs/scenario.md`, section 2). This folder has a small Python library that
exports them (`python/macon_app.py`) and documents them for other languages.

Example: `apps/examples/hello/` (stdlib HTTP server + the SDK), its spec
`apps/examples/hello.yaml` and the scenario `scenarios/byoa-hello.yaml`.

## 1. Scenario and spec

```yaml
apps:
  - name: shop
    type: container
    domain: d1
    spec: apps/examples/shop.yaml      # a file relative to the repo, or an inline mapping
    qos: {kind: simple, slo_ms: 300}
    load: {profile: ramp-burst, seed: 1}
```

```yaml
components:
  front:
    image: registry.example/front@sha256:...   # pinned by digest (a tag only gives a warning)
    port: 8080                       # default 8080; Service front:8080 in namespace app-shop
    entry: true                      # the component the load hits (exactly one; optional with one component)
    health: /health                  # optional HTTP readiness path (default: TCP check on the port)
    env: {BACKEND_URL: "http://back:8080"}
    calls: [back]                    # only used for the agent's peers (latency term)
    cpu_ms: 3                        # CPU per request: the agent's demand = arrivals x cpu_ms
  back:
    build: apps/examples/back        # local build: docker build + k3d image import (tag: back:dev,
                                     #   or set `image:`); or {context: apps, dockerfile: apps/x/Dockerfile}
    args: ["--threads", "4"]         # optional; `command` too
    resources: {requests: {memory: 128Mi}}   # optional (node CPU/memory limits are cgroups)
    migrable: true                   # the agent may move it (default false; none migrable -> warning)
    priority: 1                      # with several migrable components, the lowest moves first
    tiers: [fog, cloud]              # allowed tiers when moving (default all)
    tier: edge                       # initial placement (or node: edge-2)
    state_mib: 64                    # in-memory state: Deployment strategy Recreate
    cpu_ms: 30
load:                                # the endpoint of the entry the k6 Job hits
  path: /work                        # default /work
  method: POST                       # default GET
  body: {item: 1}                    # optional; a mapping is sent as JSON
  content_type: application/json     # default with a body
  cpu_ms_param: false                # true: append ?cpu_ms=<profile cost> as for qos-app
```

Unknown keys, a missing or repeated entry, calls to unknown components, bad
tiers/ports/env names and environment variables macon sets itself are errors.
Initial placement without `tier`/`node`: the entry on the domain's first edge,
the others on the domain's first fog. Each component gets one Deployment
(nodeSelector `continuum/name`, labels `app`, `component`, `domain`) and one
Service; the arrival schedule comes from the scenario's `load` profile and seed,
as for every app.

## 2. What macon gives each pod

| Variable | Value |
|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://$(K8S_NODE_IP):4317`, the OTel agent of the pod's node (gRPC) |
| `OTEL_RESOURCE_ATTRIBUTES` | `k8s.node.name=...,app=<app>,domain=<domain>,component=<component>` |
| `OTEL_SERVICE_NAME`, `OTEL_METRIC_EXPORT_INTERVAL` | `<app>-<component>`, `5000` (ms) |
| `K8S_NODE_NAME`, `K8S_NODE_IP` | the node (downward API) |
| `MACON_APP`, `MACON_DOMAIN`, `MACON_COMPONENT` | names |
| `MACON_ENTRY` | `true` on the entry component, else `false` |
| `MACON_CPU_S` | the spec's `cpu_ms` / 1000 (nominal CPU seconds per request) |
| `QOS_SPEC`, `QOS_WINDOW_S` | the scenario's `qos` block as JSON, `30` |

Your own `env` may refer to them (`$(K8S_NODE_IP)`), not override them.

## 3. The contract (any language)

Export these instruments over OTLP to `OTEL_EXPORTER_OTLP_ENDPOINT`, with the
resource attributes from `OTEL_RESOURCE_ATTRIBUTES` (every OTel SDK reads that
variable by default). The collector turns OTel names into Prometheus names
(dots to underscores, `_seconds` for unit `s`, `_total` for counters):

| OTel instrument | Type, unit | Prometheus | Where | Value |
|---|---|---|---|---|
| `app.qos` | gauge, 1 | `app_qos` | entry | **required**: QoS 0..1 over the last `QOS_WINDOW_S` s (below) |
| `app.arrivals` | counter | `app_arrivals_total` | entry | **required** by `reactive`/`proactive`: +1 when a request arrives (before it is served) |
| `app.stage.duration` | histogram, `s` | `app_stage_duration_seconds` | every component | time in the component per request, without waiting for downstream calls (`proactive` reads it) |
| `app.offered.cores` | gauge, 1 | `app_offered_cores` | every component | arrivals per second over the window x mean CPU seconds per request |
| `app.qos.term` | gauge, attribute `term` | `app_qos_term` | entry | optional: each QoS term |
| `app.e2e.duration` | histogram, `s`, attribute `status` | `app_e2e_duration_seconds` | entry | optional: end-to-end latency |
| `app.handled` | counter, attribute `status` (`ok`/`error`) | `app_handled_total` | every component | optional: requests finished |

Resource attributes `app`, `domain`, `component` are required (labels the agent
queries by); the node label `continuum_node` is added by the node's OTel agent.
Histogram buckets used by the SDK (seconds): 0.005 0.01 0.02 0.03 0.05 0.075 0.1
0.15 0.2 0.3 0.5 0.75 1 1.5 2.5 5 10 20 30. Several processes per pod are fine:
give each its own `service.instance.id`; the agent averages `app_qos` and sums
the rest.

QoS over the window (`QOS_SPEC`, the same code as `apps/ubench/qoswindow.py`):

- `simple` `{slo_ms}`: requests finished within `slo_ms` / (finished + still in
  flight for longer than `slo_ms`); failed requests count as outside; an idle
  window is 1.
- `graded` `{slo_ms, tau_ms}`: mean score, 1 within the SLO, `exp(-(latency -
  slo) / tau)` beyond it, failed requests 0.
- `composite` `{terms: [{metric: latency|throughput|errors, slo_ms?, weight}]}`:
  weighted sum (weights normalised); throughput = ok / arrived, errors = 1 - error
  ratio.

The agent's metrics file for the app (`metrics_conf`) is the same as for µBench:
`app_qos`, `stage_s`, `offered_cores` (5-min peak), `own_cpu_cores` (kubelet CPU
of the pod), their per-component variants, node CPU and link RTT.

## 4. Python SDK

Copy `python/macon_app.py` and `python/qoswindow.py` next to your code and
install `python/requirements.txt` (exact pins, the OpenTelemetry subset of
`apps/ubench/requirements.txt`). `qoswindow.py` must stay identical to the copies
in `apps/ubench` and `apps/qos-app` (a test checks it).

```python
from macon_app import MaconApp

macon = MaconApp()                      # everything from the env above; arguments
                                        # (app=, component=, entry=, qos=, cpu_s=) are fallbacks

def handler(req_in):
    with macon.request() as req:        # arrival, stage time, QoS, offered cores
        result = compute(req_in)
        with req.waiting():             # downstream wait: not in this component's stage time
            ok = call_backend(result)
        if not ok:
            req.fail()                  # an exception inside the block fails the request too
    return result

@macon.track                            # decorator form (sync or async functions)
def other(): ...
```

CPU per request: by default the calling thread's CPU time (`time.thread_time`),
right for one request per thread (threaded servers). In async code use
`macon.request(measure_cpu=False)` (the decorator does it) and rely on
`MACON_CPU_S`, or report it with `req.cpu(seconds)`. Without
`OTEL_EXPORTER_OTLP_ENDPOINT` (local runs) nothing is exported. One Python
process uses at most one core: the example starts `WORKERS` processes on the
same port (`SO_REUSEPORT`), each with its own `MaconApp` created after the fork.

Build the example locally: `docker build -f apps/examples/hello/Dockerfile -t hello:dev apps`
(`macon up` does it, plus `k3d image import`, for components with `build`).
