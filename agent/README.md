# MACON agent

A SPADE agent that keeps one application at a good QoS by moving it between the
nodes of the emulated edge-fog-cloud continuum. One agent per application; the
decision logic is a hot-swappable policy.

The agent is adapted from the original MACON code (agent repository
`macon-agent`, two hardcoded nodes) to the testbed: logical node names, the
testbed metrics, a least-privilege ServiceAccount, run ids and an event log.

## MAPE-K loop

Every `MONITOR_PERIOD_S` seconds (default 5):

| Stage | Behaviour | What it does |
|---|---|---|
| Monitor | `MonitorBehaviour` (periodic) | Reloads `policy.conf`, `metrics.conf` and the kubeconfig if they changed (a new kubeconfig also reloads the node inventory from the `continuum/*` node labels, as does a pod on an unknown node); finds the node of the app pod; runs every query of `metrics.conf` against Prometheus. |
| Analyze | `AnalyzeBehaviour` (periodic) | Calls `policy.should_migrate()`. Skipped while a migration is in flight. |
| Plan | `PlanBehaviour` (one shot) | Calls `policy.select_target_node()` and `get_reason()`; rejects unknown targets or the current node. |
| Execute | `ExecuteBehaviour` (one shot) | Patches the Deployment `nodeSelector` to `continuum/name: <target>`, waits until exactly one pod is left, Ready, on the target; then waits `COOLDOWN_S`. |
| Knowledge | `agent.knowledge`, `agent.nodes` | Latest metric values and the node inventory, read by the policy. |

A migration recreates the pod (no live migration). Two times are recorded:
`ready_s` (the new pod is Ready: the app serves again) and `seconds` (the old
pod is gone too; it keeps draining its queue meanwhile).

## Files

| File | Role |
|---|---|
| `agent.py` | The agent (MAPE loop, telemetry, event log). |
| `policies/<name>.py` | One policy per file, class `CustomPolicy(Policy)`. |
| `policy.conf` | Active policy, hot-reloaded. Git-ignored: written by `make experiment-prepare`. Example: `policy.conf.example`. Missing file = passive. |
| `metrics.conf` | Name -> PromQL query, hot-reloaded. |
| `requirements.txt`, `Dockerfile` | Exact pip freeze; base image pinned by digest. |

### policy.conf

```json
{"policy": "threshold", "params": {"p95_ms_max": 300, "target": "parent"}}
```

`policy` is a file name in `policies/` without `.py`; an empty value means
passive (never migrates). `params` is passed to the policy as `self.params`.
Changing the file switches the policy without restarting the agent.

### metrics.conf

```json
{"app_p95_ms": {"query": "histogram_quantile(0.95, ...) * 1000",
                "type": "per_node", "node_label": "continuum_node"}}
```

`per_node` stores `{node: value}` in `agent.knowledge[name]` (keyed by the
label `node_label`); `scalar` stores the first value. A failed or empty query
stores `None`. Current metrics: `app_p95_ms`, `app_rps`, `node_cpu_cores`,
`node_mem_bytes`, all over a 15 s rate window.

## Writing a policy

```python
# policies/example.py  (`Policy` is injected: no import needed)
class CustomPolicy(Policy):
    def should_migrate(self):           # called every cycle
        p95 = (self.agent.knowledge.get("app_p95_ms") or {}).get(self.agent.current_node)
        return p95 is not None and p95 > self.params.get("p95_ms_max", 300)

    def select_target_node(self):       # logical node name, or None to cancel
        return self.agent.nodes[self.agent.current_node].get("parent")

    def get_reason(self, target_node):  # free text, goes to the event log
        return "p95 above the limit"
```

What a policy can read:

- `self.agent.current_node`: logical node of the app (`edge-1`, `fog-1`, ...).
- `self.agent.nodes`: `{name: {k8s_name, tier, parent, profile, type}}`.
- `self.agent.knowledge`: metric values from `metrics.conf`.
- `self.params`: the `params` object of `policy.conf`.

Keep the state in the policy object (counters, last move time); it is created
again when `policy.conf` changes.

### Included: `threshold`

Reactive, with return and hysteresis (see the header of `policies/threshold.py`):

- **Leave home** when the app's p95 stays above `p95_ms_max` (300 ms) for
  `sustain` (3) cycles. Target: `sibling` (least-loaded edge under the same
  fog), `parent` (the home node's fog) or a node name.
- **Return home** when the CPU of the hosting node is below
  `return_util_max` (0.6) x home capacity for `return_sustain` (6) cycles.
- **Anti-flapping**: no move before `min_dwell_s` (60 s) after the last one.

## Outputs

**Event log** `$RESULTS_DIR/<RUN_ID>/events.jsonl`, one JSON object per line
with `t` (UTC) and `run_id`:

| kind | When | Main fields |
|---|---|---|
| `agent_started` | start | deployment, namespace, prometheus, kubeconfig |
| `kubeconfig_loaded` | start and every kubeconfig change | server, nodes |
| `policy_changed` | `policy.conf` read | policy, params |
| `metrics_changed` | `metrics.conf` read | metrics |
| `migration_planned` | Plan accepted a target | origin, target, reason, policy, params |
| `migration_done` / `migration_failed` | after Execute | origin, target, ready_s, seconds |
| `agent_stopped` | SIGTERM/SIGINT | node, migration_in_flight |

**OTLP metrics** (to the Collector, then Prometheus; label `run_id`):
`macon_app_placement{continuum_node}` (1 where the app runs),
`macon_agent_policy{policy}`, `macon_migrations_total{policy,result}`,
`macon_last_migration_seconds{policy}` (= `ready_s`). They feed the agent
panels of the Grafana dashboard *Continuum QoS*. On shutdown the agent reports
placement and policy as 0, so a stopped agent leaves no stale series.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `XMPP_DOMAIN` | `localhost` | JID domain; the agent connects to this host (`macon.local` in compose, an alias of ejabberd) |
| `AGENT_USER`, `AGENT_PASSWORD` | `cluster_agent`, `change-me` | XMPP account (auto-registered) |
| `XMPP_ALLOW_PLAIN` | `1` | Allow SASL PLAIN without TLS (ejabberd in the testbed has no TLS) |
| `PROMETHEUS_URL` | `http://localhost:9090` | Metrics source |
| `OTLP_ENDPOINT` | unset (no export) | Collector for the agent's own metrics |
| `METRICS_EXPORT_S` | `5` | OTLP export interval |
| `KUBECONFIG` | `../infra/.generated/kubeconfig-continuum.yaml` | Reloaded when its mtime changes |
| `KUBE_SERVER`, `KUBE_CONTEXT` | unset | Override API server / context |
| `APP_NAMESPACE`, `APP_DEPLOYMENT`, `APP_LABEL_SELECTOR` | `apps`, `qos-app`, `app=qos-app` | The managed application |
| `MONITOR_PERIOD_S` | `5` | MAPE period |
| `COOLDOWN_S` | `20` | Pause after each migration |
| `ROLLOUT_TIMEOUT_S` | `180` | Migration fails after this |
| `AGENT_CONFIG_DIR` | script dir | Where `policy.conf`, `metrics.conf`, `policies/` live |
| `POLICY_CONF`, `METRICS_CONF`, `APP_CONF` | `policy.conf`, `metrics.conf`, `app.conf` | File names inside `AGENT_CONFIG_DIR` (one set per agent when several run) |
| `OTEL_SERVICE_NAME` | `macon-agent` | `service.name` of the agent's OTLP metrics (label `service_name`) |
| `RESULTS_DIR`, `RUN_ID` | `../results`, `agent-<UTC time>` | Event log location |

In compose (`make agent-up`) the agent runs as the host user, mounts
`agent/` read-only as `/config`, `results/` as `/results`, and
`workloads/.generated/` as `/kube` (a directory mount, so a regenerated
kubeconfig is seen). It reaches the cluster at
`https://k3d-continuum-serverlb:6443` on the `macon_default` network.

## Kubernetes permissions

ServiceAccount `macon-agent` (`k8s/apps/macon-agent-rbac.yaml`), created by
`make apps-up`, with only: list nodes; list pods in `apps`; get and patch the
Deployment `qos-app`. `scripts/agent-kubeconfig.sh` writes its kubeconfig to
`workloads/.generated/kubeconfig-macon-agent.yaml` (never printed).

## Running it

```bash
make agent-up        # start (needs make up, cluster-up, apps-up)
make agent-logs      # follow the MAPE loop
make agent-stop
make experiment RUN=cmp POLICY=threshold PARAMS='{"target": "parent"}' PROFILE=onoff-long SEEDS="1 2 3"
make compare A=<run> B=<run>
```

`make experiment` resets the testbed before every run (fresh app pod on
`APP_NODE`, no load, all nodes idle), writes `policy.conf`, and starts the agent
with `RUN_ID` set to the run id.

## Two independent agents (MAS, arm 1)

Two sites in one cluster, each with its own onco-pipeline: site `a` in
namespace `hosp-a` (home fog-1), site `b` in `hosp-b` (home fog-2). Compose
services `agent-a` and `agent-b` (profile `mas`) run one agent per site with
the same policy and no coordination between them:

| | agent-a | agent-b |
|---|---|---|
| JID | `agent_a@macon.local` | `agent_b@macon.local` |
| Namespace | `hosp-a` | `hosp-b` |
| App / metrics conf | `app-onco-a.conf`, `metrics-onco-a.conf` | `app-onco-b.conf`, `metrics-onco-b.conf` |
| Policy conf | `policy-a.conf` | `policy-b.conf` |
| Kubeconfig | `workloads/.generated/kubeconfig-macon-agent-a.yaml` | `...-b.yaml` |
| Events | `results/<RUN>-a/events.jsonl` | `results/<RUN>-b/events.jsonl` |
| OTLP `service_name` | `macon-agent-a` | `macon-agent-b` |

The metrics confs read the app QoS and stage times of their own site
(`site="a"` / `site="b"`); node CPU and link RTT are global, so each agent
sees the load of the other site. `analysis` may move to any fog or cloud node,
including the other site's fog and the shared cloud-1.

```bash
# needs make up, cluster-up and both sites deployed (namespaces hosp-a, hosp-b)
make mas-up RUN=mas001                 # prepare + start both (POLICY=qos_threshold PARAMS='{}' by default)
make mas-logs                          # follow both MAPE loops
make mas-prepare POLICY=passive        # change the policy of both agents (hot reload, no restart)
make mas-stop                          # stop both
make mas-clean                         # stop + remove their RBAC, kubeconfigs and policy-a/b.conf
```

`make mas-prepare` (`scripts/mas-agents.sh`) checks that both sites exist,
applies `k8s/apps/macon-agent-rbac-hosp-{a,b}.yaml` (per site: list pods in
its namespace, get/patch only its `onco-analysis` Deployment, list nodes),
writes each kubeconfig (never printed), registers the XMPP accounts
(`AGENT_A_USER`/`AGENT_A_PASSWORD`, `AGENT_B_*`; default `agent_a`/`agent_b`,
`change-me`) and writes `policy-a.conf` / `policy-b.conf`. The single
`agent` service and `make agent-up` are unchanged.

## Limitations

- One application, one Deployment, one replica; the whole app moves.
- XMPP is used only for the agent identity: there is no agent-to-agent protocol
  yet (planned for the multi-agent version).
- Target selection is per policy (`sibling`, `parent`, fixed node); a
  general selection by hierarchy, link latency and free CPU is future work.
