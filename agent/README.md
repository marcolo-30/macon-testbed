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
| `cnp.py` | Contract Net between agents (reservations, CFP/PROPOSE, behaviours). |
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

A policy is the user's way to change how the agent decides, and so to compare
strategies. It implements the three functions of the MACON interface; monitoring
and execution stay in the agent:

```python
# policies/example.py  (`Policy` is injected: no import needed)
import policy_lib as lib              # helpers the agent offers (optional)

class CustomPolicy(Policy):
    def get_required_metrics(self):   # what the Monitor queries (PromQL)
        return {"app_qos": 'avg(app_qos{app="{app}"})'}

    def should_migrate(self):         # Analyze, every cycle: does the state need a move?
        return self.agent.knowledge.get("app_qos", 1.0) < self.param("qos_min", 0.8)

    def select_target_node(self):     # Plan: where (a node, lib.REMOTE, or None to cancel)
        node, scores = lib.best_node(self.agent, self.agent.target_component,
                                     qos=self.agent.knowledge.get("app_qos"))
        return node
```

- **Metrics**: placeholders `{app}`, `{namespace}`, `{component}`, `{cpu_s}` are
  filled by the agent from the app conf, so a policy works for any application.
  The agent always adds its own metrics (`node_cpu_cores`, `link_rtt_ms`). A policy
  without `get_required_metrics()` uses `metrics.conf` (older policies).
- **What the agent does, for every policy**: chooses the component to move (the
  app conf's `migrable` components, lowest `priority` first, else the slowest
  stage), asks other agents when `select_target_node()` returns `lib.REMOTE`
  (Contract Net), decides which of its nodes it offers to them, and explains each
  move in the event log (a policy may set `self.why` to add its own reason).
- **What a policy can read**: `self.agent.knowledge` (metric values), `.nodes`
  (`{name: {tier, parent, profile, ...}}`), `.placement` (`{component: node}`),
  `.home` (where each component started), `.arrived` (when it last moved),
  `.target_component`, and `self.params` / `self.param(name, default)` from
  `policy.conf`. Keep state in the policy object (it is recreated when
  `policy.conf` changes).
- **Helpers** (`agent/policy_lib.py`): `demand`, `free`, `stay_free`, `score`,
  `best_node` (best node of my domain, or REMOTE), `breach_if_moved`,
  `go_home_by_cost`, `home_lent`.

### Included

| Policy | When | Where |
|---|---|---|
| `passive` | never | - |
| `reactive` | QoS < `qos_min` for `sustain` checks (default 1) | `best_node`; back home by cost (`return`: cost / rule / never) |
| `proactive` | P(breach within H) >= `p_min` from a tree (`model`: .pkl or .json from `ml/train_tree.py`), QoS < `qos_min` as fallback | the same as `reactive` |

Node scores use `fit = free / (demand x fit_margin)` (default 1.3, at most 1): a node
that fits just barely loses to one with room to spare.

`reactive` and `proactive` share `select_target_node()`, so they differ only in
when they act. Older policies (v0.4-v0.6: `threshold`, `qos_threshold`, `qos_cnp`,
`proactive_trend`, `proactive_tree`) are in `policies/legacy/` and are selected as
`legacy/<name>` to reproduce earlier results.

## Outputs

**Event log** `$RESULTS_DIR/<RUN_ID>/events.jsonl`, one JSON object per line
with `t` (UTC) and `run_id`. Every event is also printed on stdout as one line
`MACON_EVENT <json>`, so a pod's events can be collected with `kubectl logs`.
With `RESULTS_DIR` set to an empty string (pods) or not writable, stdout only.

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
| `XMPP_DOMAIN` | `localhost` | JID domain (`macon.local` in compose, an alias of ejabberd) |
| `XMPP_SERVER`, `XMPP_PORT` | the JID domain, `5222` | Host and port to connect to (`host.k3d.internal` from a pod) |
| `AGENT_USER`, `AGENT_PASSWORD` | `cluster_agent`, `change-me` | XMPP account (auto-registered) |
| `XMPP_ALLOW_PLAIN` | `1` | Allow SASL PLAIN without TLS (ejabberd in the testbed has no TLS) |
| `METRIC_SOURCE` | `prometheus` | Metric source (`backends.py`), or `package.module:Class` implementing `MetricSource.query` |
| `PROMETHEUS_URL`, `METRIC_TIMEOUT_S` | `http://localhost:9090`, `5` | Prometheus source |
| `ACTUATOR` | `nodeselector` | How a component moves (`backends.py`): patch the Deployment's nodeSelector to `<NODE_NAME_LABEL>: <target>` and wait for the rollout; or `package.module:Class` implementing `Actuator.move` |
| `NODE_NAME_LABEL`, `NODE_TIER_LABEL`, `NODE_PARENT_LABEL`, `NODE_PROFILE_LABEL`, `NODE_TYPE_LABEL` | `continuum/name`, `.../tier`, `.../parent`, `.../profile`, `.../type` | Node label keys of the inventory (nodes without the name label are ignored) |
| `KUBE_AUTH` | `auto` | `auto`: `KUBECONFIG` if set, else the pod's ServiceAccount token (in-cluster), else the default kubeconfig; or force `kubeconfig` / `incluster` |
| `OTLP_ENDPOINT` | unset (no export) | Collector for the agent's own metrics |
| `METRICS_EXPORT_S` | `5` | OTLP export interval |
| `KUBECONFIG` | `../infra/.generated/kubeconfig-continuum.yaml` | Reloaded when its mtime changes |
| `KUBE_SERVER`, `KUBE_CONTEXT` | unset | Override API server / context |
| `APP_NAMESPACE`, `APP_DEPLOYMENT`, `APP_LABEL_SELECTOR` | `apps`, `qos-app`, `app=qos-app` | The managed application |
| `MONITOR_PERIOD_S` | `5` | MAPE period |
| `COOLDOWN_S` | `20` | Pause after each migration |
| `ROLLOUT_TIMEOUT_S` | `180` | Migration fails after this |
| `AGENT_CONFIG_DIR` | script dir | Where `policy.conf`, `metrics.conf`, `app.conf` live |
| `POLICIES_DIR` | `AGENT_CONFIG_DIR/policies` if it exists, else the image's `policies/` | Policy files |
| `POLICY_CONF`, `METRICS_CONF`, `APP_CONF` | `policy.conf`, `metrics.conf`, `app.conf` | File names inside `AGENT_CONFIG_DIR` (one set per agent when several run) |
| `OTEL_SERVICE_NAME` | `macon-agent` | `service.name` of the agent's OTLP metrics (label `service_name`) |
| `RESULTS_DIR`, `RUN_ID` | `../results`, `agent-<UTC time>` | Event log location (empty `RESULTS_DIR`: stdout only) |

In compose (`make agent-up`) the agent runs as the host user, mounts
`agent/` read-only as `/config`, `results/` as `/results`, and
`workloads/.generated/` as `/kube` (a directory mount, so a regenerated
kubeconfig is seen). It reaches the cluster at
`https://k3d-continuum-serverlb:6443` on the `macon_default` network.

The settings are parsed in `agentconf.py` (pure functions, tested in
`tests/test_agentconf.py`); the metric source and the actuator are small
interfaces in `backends.py`. On a cluster other than the testbed, set the
label keys, `PROMETHEUS_URL` and the XMPP server; the rest keeps working.

## Running as a pod (scenarios, v0.7)

`macon/agents.py` generates the agents of a scenario (docs/scenario.md, section 3)
as Kubernetes objects in the namespace `macon-agents`:

| Object | Per | Content |
|---|---|---|
| Deployment `agent-<domain>` | domain | 1 replica, `Recreate`, pinned to the domain's first fog, image `macon-agent:dev` (built from `agent/`, `k3d image import`) |
| Deployment `agent-<cloud>` | cloud (`cloud_agent: true`) | monitor-only (no components, passive), on its cloud node |
| ConfigMap `agent-<x>-conf` | agent | `app.conf`, `metrics.conf` (from the app plug-in plus node CPU / link RTT) and `policy.conf`, mounted at `/config` (hot reload still works) |
| ServiceAccount `agent-<x>` | agent | in-cluster auth (no kubeconfig) |
| ClusterRole `macon-agents-<scenario>` | scenario | get/list nodes and pods (inventory, placement, hosts' pod check) |
| Role `macon-agent-<x>` in the app namespace | agent with an app | get/list/watch Deployments, patch only the migrable ones |
| Secret `macon-agents-xmpp` | scenario | one random password per XMPP account (`agent_<x>`, dashes as underscores), registered with `ejabberdctl` on every render; never printed |

Each pod gets `PEERS` (all other agents), `OFFER_NODES` (its domain's nodes;
cloud agent: its cloud), `AGENT_NODE`, `RUN_ID`, `RESULTS_DIR=""` (events on
stdout) and the management plane at `host.k3d.internal` (CoreDNS NodeHosts entry
of k3d): Prometheus `:9090`, ejabberd `:5222` (`XMPP_SERVER`; the JID domain stays
`macon.local`), OTel Collector `:4317`. The container runs as UID 1000 with a
read-only root filesystem; requests 50m CPU / 128 Mi, limit 512 Mi (about
185 Mi in use).

```bash
python3 -m macon.agents render  scenario.json reactive run1   # Secret values redacted
python3 -m macon.agents build   [image]                        # docker build + k3d image import
python3 -m macon.agents deploy  scenario.json reactive run1    # register XMPP, apply, wait
python3 -m macon.agents collect scenario.json run1 results/run1  # agent-<x>/events.jsonl + agent.log
python3 -m macon.agents delete  scenario.json                  # objects + XMPP accounts
```

`macon run` calls `render`, `build` and `collect` itself. Limitation: an agent
manages one application; a domain with several apps gets an agent for the
first one (a warning names the others).

## Multi-agent coordination: Contract Net

Several agents share one cluster (e.g. `agent_a` for hospital A, home fog-1;
`agent_b` for hospital B, home fog-2; `agent_cloud`, which manages no app and
offers cloud-1). When a component does not fit in its own site, its agent
negotiates a node with its peers using FIPA Contract Net, peer to peer
(`cnp.py`; the policy `qos_cnp` uses it). Enabled only when `PEERS` or
`OFFER_NODES` is set; otherwise the agent behaves as before.

Every agent plays both roles: **initiator** for its own components and
**participant** for the nodes it is responsible for (`OFFER_NODES`). An agent
never offers a node it does not list there.

### Sequence

```
initiator (agent_a)                     participants (agent_b, agent_cloud)
  policy: QoS low, analysis does not fit in my site
  CFP --------------------------------->  reserve capacity for CNP_TTL_S, or
  <------------------------- PROPOSE / REFUSE (until deadline = now + CNP_CFP_TIMEOUT_S)
  pick the best score (>= staying + margin)
  ACCEPT_PROPOSAL --------------------->  winner: reservation accepted (CNP_ACCEPT_TTL_S)
  REJECT_PROPOSAL --------------------->  others: reservation released
  Execute: patch nodeSelector, wait for the rollout
  INFORM {result: done} --------------->  reservation becomes "occupied" (lease)
   (or FAILURE) ----------------------->  reservation released
  every CNP_LEASE_S while the component runs there:
  INFORM {result: renew} -------------->  lease extended (CNP_LEASE_S x CNP_LEASE_MISSES)
  ... later the component leaves that node (e.g. returns home)
  RELEASE ----------------------------->  occupied capacity released
                                          INFORM {event: capacity_freed} -> other agents
```

### Messages

SPADE messages with a JSON body; `thread` = conversation id. Metadata:
`protocol=fipa-contract-net`, `performative`, `conversation_id`,
`ontology=macon-placement`, `language=json`, and `cnp_role` (the sender's role,
`initiator` or `participant`). Each role has a `CyclicBehaviour` whose
template matches the protocol, the sender role and its performatives.

| Performative | From -> to | Body |
|---|---|---|
| `cfp` | initiator -> each peer | component, demand_cores, state_mib, tiers, origin, peer_nodes (where the component's peers run), deadline (Unix time) |
| `propose` | participant -> initiator | node, tier, profile, capacity_cores, measured_cores, reserved_cores, free_cores, fit, rtt_peers_ms, rtt_origin_ms, local_score, reserved_until, component |
| `refuse` | participant -> initiator | reason (`no_offer_nodes`, `no_capacity`, `tier_not_allowed`, `origin_node`, `no_cpu_metric`, `kept_for_own_app`, `deadline_passed`), component |
| `accept-proposal` | initiator -> winner | node, component |
| `reject-proposal` | initiator -> other proposers | node, component, reason (`not_selected`, or `late` for a PROPOSE after the deadline) |
| `inform` | initiator -> host | result=done (migration finished) or result=renew (lease keep-alive); node, component, cores, lease_s, namespace, selector |
| `inform` | participant -> other agents | event=capacity_freed, node, cores, reason, offer_nodes (accepted/occupied capacity came back) |
| `failure` | initiator -> host | node, component, reason=migration_failed |
| `failure` | participant -> initiator | reason `reservation_expired` (ACCEPT arrived after the TTL), `host_stopped` (the host is stopping), `unknown_contract` (renewal for a node it does not offer), `component_gone` (pod check) |
| `release` | initiator -> host | node, component, reason (none = the component left, `holder_stopped`, `component_moved`) (testbed extension) |

`cfp` also carries `namespace` and `selector` of the component (for the
host's pod check); `propose` and `refuse` carry the participant's
`offer_nodes`, so initiators learn which nodes each peer can offer.

### Reservations and free capacity

A participant handles one message at a time, so concurrent CFPs see each
other's reservations and a node is never promised twice.

```
free = capacity(profile) - max(measured CPU, occupied) - pending - CNP_MARGIN_CORES
```

`capacity` is 1 / 2 / 4 cores for rpi / gateway / vm (`CNP_CAPACITY_CORES`);
`measured` is `node_cpu_cores` from the agent's knowledge (a node without a
measurement is not offered); `pending` = proposed + accepted reservations
(not running yet); `occupied` = components hosted for others (already in the
measured CPU once they run, hence the max). A participant proposes its offered
node with the best local score if `free >= CNP_MIN_FIT x demand`.

| State | Created by | Ends with |
|---|---|---|
| proposed | PROPOSE | ACCEPT (-> accepted), REJECT, or `CNP_TTL_S` |
| accepted | ACCEPT | INFORM done (-> occupied), FAILURE, or `CNP_ACCEPT_TTL_S` |
| occupied | INFORM done (or a renewal of an unknown contract: adopted) | RELEASE, lease over, component gone |

The initiator scores the proposals with the `qos_threshold` where-score,
`fit - w_rtt x rtt_peers_ms / 50 - w_cost x tier_cost / 4` (weights from the
policy params), and accepts the best only if it beats staying by `margin`.
Its own site is tried first, with free CPU counted after the reservations it
holds for others.

`qos_cnp` keeps a node for its own app (refuses with `kept_for_own_app`) while
its QoS is below `qos_min`, while it is migrating, and while one of its
components is away from that node (so it can come back). An agent without
`can_offer` in its policy (e.g. `agent_cloud`, passive) offers all its nodes.

### Lease, stop and backoff

**Lease.** An occupied reservation is a lease. While its component runs on
the host's node, the holder sends `inform` result=renew every `CNP_LEASE_S`
(15 s); the host extends the lease to `lease_s x CNP_LEASE_MISSES` (45 s) from
the last renewal and frees it when it runs out (`cnp_release`
reason=`lease_expired`), e.g. when the holder agent died. The holder stops
renewing and sends RELEASE (`component_moved`) if Monitor sees its component
on another node twice in a row while no migration is running. A renewal for a
contract the host does not know (it restarted and lost its memory) re-creates
it as occupied (`cnp_occupied` adopted=true) if the node is in its
`OFFER_NODES`; otherwise the host answers `failure unknown_contract` and the
holder drops the contract. `CNP_LEASE_S=0` disables the lease (occupied until
RELEASE, as before).

**Pod check.** Every `CNP_LEASE_S` the host also lists the holder's pods
(`namespace` + `selector` from the CFP) on its node. After
`CNP_POD_ABSENT_CHECKS` (2) checks in a row without a live pod, it frees the
reservation (`component_gone`) and tells the holder (`failure
component_gone`). It needs `list pods` in the holder's namespace; without it
(the per-site RBAC only allows the agent's own namespace) the check is skipped
(`cnp_pod_check_unavailable`, once per namespace) and only the lease applies.

**Stop.** `ContractNet.start()` wraps `agent.stop()`, so SIGTERM / Ctrl+C
(`agent.py` calls `agent.stop()`) first runs `ContractNet.shutdown()` while
XMPP is still connected:

- as holder: RELEASE (`holder_stopped`) for every contract it holds (its
  component may keep running there; the host still counts it in the measured
  CPU);
- as initiator: REJECT (`initiator_stopped`) the proposals of open
  negotiations, which end without award (`cnp_no_award` reason=`stopping`);
- as host: FAILURE `host_stopped` for proposed and accepted reservations (the
  initiator drops the contract; a migration already running still finishes),
  and CFPs that arrive meanwhile are refused (`host_stopping`). Occupied
  reservations are kept: their holders keep renewing, and a restarted host
  adopts them again. Their holders are not told, because nothing changed for
  the component.

**Capacity freed.** When a host frees accepted or occupied capacity (release,
failure, lease over, pod check), it sends `inform` event=capacity_freed to its
`PEERS` and to every agent that has sent it a CFP (except the holder). An
agent without `PEERS` (e.g. `agent_cloud`) learns its initiators from their
CFPs.

**CFP backoff (`qos_cnp`).** After k consecutive negotiations without award
for a component, its next CFP waits `cfp_backoff_s x cfp_backoff_factor^(k-1)`,
capped at `cfp_backoff_max_s` (30, 30, 60, 120, 240, 300, 300 s with the
defaults); without failures `cfp_backoff_s` is still the minimum time between
two CFPs. The backoff ends with an award, when the app QoS is back at or above
`qos_min`, or when a peer announces freed capacity after the last CFP. A CFP is
not sent to a peer known (from its replies) to offer only the node where the
component already runs, or only nodes of tiers it may not use; if no peer is
left, there is no CFP (`cnp_cfp_skipped`).

| Param (`qos_cnp`, policy.conf) | Default | Meaning |
|---|---|---|
| `cfp_backoff_s` | 30 | Minimum time between CFPs; first backoff step |
| `cfp_backoff_factor` | 2 | Multiplier per consecutive negotiation without award |
| `cfp_backoff_max_s` | 300 | Backoff cap |
| `demand_headroom` | 1.1 | `offered_cores` x this = demand in the CFP |
| `lend_home` | true | Offer my home node while my component is away |
| `local_min_fit` | 0.8 | A node of my own site must cover this share of the demand |

**MAPE behaviours and messages.** SPADE gives a message to every behaviour
whose template matches, and a behaviour without template matches everything.
The MAPE behaviours (`agent.py`) use `cnp.receives_nothing` as `match`, so
Contract Net messages only reach the participant and initiator behaviours
(whose templates are disjoint by `cnp_role`); Sweep and Lease have a template
that matches nothing.

**Hierarchical variant (future):** a `continuum` manager can reuse the same
messages: towards an initiator it is a participant; towards the site agents
below it, an initiator that forwards the CFP and answers with the best
child proposal.

### Events

All in `events.jsonl`, with `conv` = conversation id:

| kind | Fields |
|---|---|
| `cnp_started` | peers, offer_nodes, ttl_s, accept_ttl_s, cfp_timeout_s, margin_cores, min_fit, lease_s, lease_misses, pod_check, pod_absent_checks |
| `cnp_msg` | dir (`in`/`out`), performative, conv, peer, role, body (one per message) |
| `cnp_cfp_start` | conv, component, peers, cfp |
| `cnp_award` / `cnp_no_award` | conv, component, participant, node, scores, proposals, refusals, missing (peers that did not answer), negotiation_s, min_score; no_award also streak (consecutive), or reason=`stopping` |
| `cnp_cfp_skipped` | component, origin, reason=`no_useful_peers`, peer_offers |
| `cnp_reserve` | conv, state (proposed/accepted), node, cores, holder, component |
| `cnp_occupied` | conv, node, cores, holder, component, lease_s, adopted (renewal of an unknown contract) |
| `cnp_release` | conv, reason (`rejected`, `expired`, `failure`, `released`, `lease_expired`, `component_gone`, `component_moved`, `holder_stopped`, `host_stopped`), node, cores, holder, component, state |
| `cnp_contract_broken` | conv, participant, contract, reason (`reservation_expired`, `host_stopped`, `unknown_contract`, `component_gone`) |
| `cnp_pod_check_unavailable` | namespace, error, status (once per namespace) |
| `cnp_shutdown` | released, rejected, failed (convs), kept_occupied |

Messages per negotiation = count of `cnp_msg` with `dir=out` per `conv`;
negotiation time = `negotiation_s` of `cnp_award`/`cnp_no_award`.

### Environment

| Variable | Default | Meaning |
|---|---|---|
| `PEERS` | unset | Comma-separated JIDs to send CFPs to |
| `OFFER_NODES` | unset | Comma-separated logical nodes this agent may offer (its site) |
| `CNP_TTL_S` | `20` | Lifetime of a proposed reservation |
| `CNP_ACCEPT_TTL_S` | `240` | Lifetime of an accepted reservation without INFORM (covers the rollout) |
| `CNP_CFP_TIMEOUT_S` | `3` | Deadline for proposals |
| `CNP_MARGIN_CORES` | `0.2` | Safety margin subtracted from free capacity |
| `CNP_MIN_FIT` | `1.0` | Minimum free / demand to propose (1 = the whole demand fits) |
| `CNP_CAPACITY_CORES` | `{"rpi": 1, "gateway": 2, "vm": 4}` | Capacity per profile (JSON) |
| `CNP_LEASE_S` | `15` | Holder: renewal period of occupied contracts (0 = no lease) |
| `CNP_LEASE_MISSES` | `3` | Host: lease = holder's lease_s x this |
| `CNP_POD_CHECK` | `1` | Host: check that hosted components still have a pod on the node |
| `CNP_POD_ABSENT_CHECKS` | `2` | Host: checks in a row without a pod before freeing |

### Tests

`tests/test_cnp.py` (no Kubernetes): pure logic, the `qos_cnp` where, and
three SPADE agents over the testbed's ejabberd (best proposal accepted, others
rejected, INFORM/RELEASE, two concurrent 2.7-core CFPs for the 4-core cloud,
TTL expiry, late PROPOSE). `tests/test_cnp_robust.py` (no XMPP, no
Kubernetes: stub agents on an in-memory bus that dispatches like SPADE): lease
renewal and expiry, adoption after a host restart, pod check, release on stop
(holder, host, open negotiation), no CFP to peers offering only the origin,
the `qos_cnp` backoff and its resets, message templates, narration. In the
agent image:

```bash
docker run --rm --network host -u 1000:1000 -v "$PWD/agent:/w:ro" -w /w \
  --entrypoint python macon-agent:latest -m unittest discover -s tests -v
```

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
- Contract Net coordinates placements between agents (see above); without
  `PEERS`/`OFFER_NODES`, XMPP is used only for the agent identity.
- Target selection is per policy (`sibling`, `parent`, fixed node); a
  general selection by hierarchy, link latency and free CPU is future work.
