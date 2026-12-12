# Bring your own application (v0.8.0)

How to run the MACON agents on your own application, without writing a Python
plug-in. The app is declared with `type: container`; the agents only need it to
export the QoS contract. Worked example: `apps/examples/hello` (two components,
`front` -> `back`, `back` migrable) and `scenarios/byoa-hello.yaml`.

## 1. Make the app export the contract

Every component sends a few OpenTelemetry metrics to the OTel agent of its node
(`macon` sets `OTEL_EXPORTER_OTLP_ENDPOINT` and the resource attributes). The
full list, units and attributes are in [`apps/sdk/README.md`](../apps/sdk/README.md):

| Series | Where | Needed by |
|---|---|---|
| `app_qos` (0..1, over the last 30 s) | entry | every policy |
| `app_arrivals_total` | entry | `reactive`, `proactive` |
| `app_stage_duration_seconds` | every component | `proactive` |
| `app_offered_cores` | every component | recommended for migrable components |

- **Python**: copy `apps/sdk/python/{macon_app.py,qoswindow.py}`, install
  `apps/sdk/python/requirements.txt`, and wrap each request in
  `with macon.request() as req:` (SDK README, section 4).
- **Other languages**: export the same instruments with that language's
  OpenTelemetry SDK (SDK README, section 3, "The contract (any language)").

The QoS is computed by the app from the scenario's `qos` block, which `macon`
passes in `QOS_SPEC`.

## 2. Describe the components (spec)

Start from [`scenarios/templates/app-spec.yaml`](../scenarios/templates/app-spec.yaml):

- one entry per component: `image` (pinned by digest) or a local `build`, `port`,
  `health`, `env`;
- `entry: true` on the component that receives the load;
- `migrable: true` on what the agent may move, with the allowed `tiers` and the
  initial `tier` or `node`;
- `cpu_ms`: nominal CPU per request (the agent's demand estimate), `state_mib` if
  the component carries state, `calls` (only used for the agent's latency term);
- `load`: the endpoint k6 hits (`path`, `method`, optional `body`).

`macon/apps/container.py` lists every key; unknown keys are an error.

## 3. Write the scenario

Start from [`scenarios/templates/byoa.yaml`](../scenarios/templates/byoa.yaml):
your app (`type: container`, `spec`, `qos`, `load` profile and seed), the
domains, the agents' policy and the arms and seeds. Node and link profiles can
be set in the same file (`docs/scenario.md`, "Node and link profiles").

## 4. Check, deploy, check the contract

```bash
python3 -m macon validate scenarios/<yours>.yaml            # schema and spec, offline
python3 -m macon topology scenarios/<yours>.yaml            # nodes, domains, where each component starts
python3 -m macon up       scenarios/<yours>.yaml --arm none  # app only (builds and imports local images)
make load-run ...                                            # or one short macon run (below), so the counters exist
python3 -m macon validate scenarios/<yours>.yaml --live     # the contract, in Prometheus
```

`--live` prints PASS / WARN / FAIL per series and exits non-zero on a FAIL:
`app_qos` missing or outside 0..1, missing `domain` / `continuum_node` labels,
a series a policy of the scenario needs. Counters appear with the first
request, so run it during or right after a load (`--window-s` to look further
back).

## 5. Run the experiment

```bash
python3 -m macon run    scenarios/<yours>.yaml     # every arm x seed -> results/<scenario>-<arm>-s<seed>/
python3 -m macon report scenarios/<yours>.yaml     # medians per arm, paired comparison
```

Grafana, dashboard `Continuum / Scenario run`, shows the QoS, the load, the
placement and the agents' decisions of each run.

## What to expect

- A migration recreates the pod (no live migration); state is restored with the
  spec's `state_mib` (and the app's own restore time).
- The node CPU limits are cgroup quotas: a component helps only if it can use
  more than one core when moved to a bigger node (one Python process uses at
  most one core; start several workers).
- The agent moves one component at a time; with several apps in a domain, one
  agent manages them all (`agents.per_app` sets their priority).
