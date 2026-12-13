# MACON agent

A SPADE agent that keeps one or several applications at a good QoS by moving
their components between the nodes of the edge-fog-cloud continuum. Since v0.7 the agents run as
pods, one per domain (a fog and its edges), plus a monitor-only agent per cloud
node; agents negotiate nodes outside their domain with FIPA Contract Net over
XMPP. The decision logic is a hot-swappable policy.

The agent started as the original MACON code (repository `macon-agent`, two
hardcoded nodes) and was made general: logical node names from labels, any
application described by an app conf, configurable metric source and actuator,
in-cluster auth, run ids and an event log.

## MAPE-K loop

Every `MONITOR_PERIOD_S` seconds (default 5):

| Stage | Behaviour | What it does |
|---|---|---|
| Monitor | `MonitorBehaviour` (periodic) | Reloads `policy.conf` and `metrics.conf` if they changed; refreshes the node inventory from the node labels (`continuum/*` by default) when needed; finds the node of every component (`placement`); runs the policy's metrics (plus the agent's own: node CPU, link RTT) against the metric source. Every managed app. |
| Analyze | `AnalyzeBehaviour` (periodic) | Calls `policy.should_migrate()` of every app. Skipped while a migration is in flight, and for an app without components. |
| Plan | `PlanBehaviour` (one shot) | The agent chooses the component (what); `policy.select_target_node()` chooses the node (where), or `lib.REMOTE` to ask the other agents (Contract Net). Unknown targets and the current node are rejected (`migration_skipped`). With several apps wanting a move, one at a time (see "Several apps"). |
| Execute | `ExecuteBehaviour` (one shot) | The actuator moves the component (default: patch its Deployment's `nodeSelector` to `continuum/name: <target>` and wait until one pod is Ready on the target); then waits `COOLDOWN_S`. |
| Knowledge | `agent.knowledge`, `.nodes`, `.placement` | Latest metric values, node inventory and where each component runs, read by the policy. |

A migration recreates the pod (no live migration). Two times are recorded:
`ready_s` (the new pod is Ready: the component serves again) and `seconds` (the
old pod is gone too; it keeps draining its queue meanwhile).

## Files

| File | Role |
|---|---|
| `agent.py` | The agent (MAPE loop, telemetry, event log). |
| `agentconf.py`, `backends.py` | Settings from the environment (pure, tested); metric source and actuator interfaces. |
| `cnp.py` | Contract Net between agents (reservations, CFP/PROPOSE, lease, behaviours). |
| `policy_lib.py` | Helpers for policies (demand, free CPU, node score, best node, return home). |
| `placement_cost.py` | Expected cost of staying vs going home (return rule `cost`). |
| `predict_features.py`, `predict_tree.py` | Features and tree evaluator of the proactive policy (models from `ml/`). |
| `narrate.py` | One plain-language sentence per event (Grafana MAS and run dashboards). |
| `policies/<name>.py` | One policy per file, class `CustomPolicy(Policy)`; older ones in `policies/legacy/`. |
| `app-*.conf`, `metrics*.conf`, `policy.conf.example` | Confs of the compose setups (v0.4-v0.6, see the end); scenarios generate their own. |
| `pyproject.toml`, `__init__.py`, `__main__.py` | The installable distribution `macon-agent` (import package `macon_agent`, console script `macon-agent`); see "Use the agent on your own cluster". |
| `requirements.txt`, `requirements-ml.txt`, `Dockerfile` | Exact pins; base image pinned by digest; image `macon-agent` (installs the package). |
| `examples/agent-pod.yaml` | Example ConfigMap + Deployment for a cluster without the testbed. |
| `tests/` | Unit tests (policies, prediction, cost, settings, Contract Net, several apps). |

### app.conf

The application the agent manages: its components and which of them may move.
`macon` writes it from the app plug-in (`agent_conf`); e.g. for µBench `chain-3`:

```json
{"name": "chain", "namespace": "app-chain",
 "components": {
   "gateway": {"deployment": "gateway", "selector": "...", "migrable": false, "peers": ["logic"], "cpu_s": 0.003},
   "logic":   {"deployment": "logic", "selector": "...", "migrable": true, "priority": 1,
               "tiers": ["edge", "fog", "cloud"], "peers": ["gateway", "store"], "state_mib": 64, "cpu_s": 0.03},
   "store":   {"deployment": "store", "selector": "...", "migrable": false, "peers": ["logic"], "cpu_s": 0.005}}}
```

`selector` defaults to `app=<deployment>`, `migrable` to false. An empty
`components` (the cloud agent) makes a monitor-only agent. Without an app conf,
the agent manages one component from `APP_DEPLOYMENT` / `APP_LABEL_SELECTOR`.
With one app conf, `APP_NAMESPACE` is its namespace. For several apps, see
"Several apps" below.

### policy.conf

```json
{"policy": "reactive", "params": {"qos_min": 0.8, "return": "rule"}}
```

`policy` is a file name in `policies/` without `.py` (`legacy/<name>` for the
older ones); empty or missing means passive (never migrates). `params` reaches
the policy as `self.params` / `self.param(name)`, over the policy's `DEFAULTS`.
Changing the file switches the policy without restarting the agent.

### metrics.conf

```json
{"node_cpu_cores": {"query": "k8s_node_cpu_utilization_ratio",
                    "type": "per_node", "node_label": "continuum_node"}}
```

`per_node` stores `{label value: value}` in `agent.knowledge[name]`, keyed by
`node_label`; `scalar` stores the first value; a failed or empty query stores
`None`. A policy that defines `get_required_metrics()` adds its own queries;
`macon` writes metrics.conf with the app's queries plus node CPU and link RTT.

### Several apps: apps.conf

An agent manages several applications (e.g. all the apps of its domain) when its
config dir holds `apps.conf` (`APPS_CONF`); without it, the single-app files
above are used exactly as before.

```json
{"apps": [
  {"name": "shop", "app_conf": "app-shop.conf", "metrics_conf": "metrics-shop.conf",
   "namespace": "app-shop"},
  {"name": "blog", "app_conf": "app-blog.conf", "metrics_conf": "metrics-blog.conf",
   "namespace": "app-blog", "priority": 1, "params": {"qos_min": 0.9}}]}
```

Only `app_conf` is required; `name` and `namespace` default to those of the app
conf (then `APP_NAMESPACE`), `metrics_conf` to `metrics.conf`. Names must be
unique; apps.conf is read at start (the app and metrics confs are still
hot-reloaded). `macon` writes this layout for a domain with several apps.

- **Per app**: components, namespace, placement, home, knowledge (its own queries,
  placeholders filled with its name / namespace) and **its own policy object**:
  the policy of `policy.conf`, with the app's `params` over policy.conf's. A
  policy sees its app as `self.agent` (class `App`: everything else, such as
  `nodes`, `cnp`, `migration_in_flight`, is the agent's), so policies work
  unchanged.
- **One migration at a time.** Every cycle each app's `should_migrate()` runs
  (policies count checks). The apps that want a move are planned in this order:
  lowest app `priority` (apps.conf; apps without one come after), then the worst
  QoS (`app_qos`; unknown = 1.0), then apps.conf order. The first one with a
  valid move is executed; the later ones get `migration_deferred` and are asked
  again next cycle (after the cooldown). An app with no valid move
  (`migration_skipped`) does not block the next one in the same cycle. A
  proactive alarm consumed by a deferred app is not re-raised until it re-arms;
  its QoS fallback still applies.
- **Capacity across apps.** `policy_lib.free`, `stay_free` and `breach_if_moved`
  count the components of the agent's other apps on a node
  (`policy_lib.cores_on`: offered load of a migrable component, else its pod's
  CPU) as `max(measured CPU, those cores + capacity hosted for other agents)`.
  So right after one app moves onto a node, before its CPU shows in the measured
  value, another app does not plan onto the same cores.
- **Contract Net.** As participant, the free CPU offered to peers counts the
  components of all my apps on the node (`agent.committed_cores`) and every app
  must agree to offer it (`can_offer` of each, or its policy's own); no offers
  while any app migrates. As initiator, CFPs, contracts and the CFP backoff use
  `<app>/<component>` as component name (two apps may both have a `logic`), so
  the hosts' events name the app. With one app both are as in v0.7 (bare
  component names; offers count the measured CPU only).
- Events of an app carry `app`; OTLP placement has the `app` label, and so do
  `macon_migrations_total` and `macon_last_migration_seconds`.

## Writing a policy

A policy is the way to change how the agent decides, and so to compare
strategies. It implements the three functions of the MACON interface; monitoring
and execution stay in the agent:

```python
# policies/example.py  (`Policy` is injected: no import needed)
import policy_lib as lib              # helpers the agent offers (optional)

class CustomPolicy(Policy):
    DEFAULTS = {"qos_min": 0.8}       # params, overridden by policy.conf

    def get_required_metrics(self):   # what the Monitor queries (PromQL)
        return {"app_qos": 'avg(app_qos{app="{app}"})'}

    def should_migrate(self):         # Analyze, every cycle: does the state need a move?
        return (self.agent.knowledge.get("app_qos") or 1.0) < float(self.param("qos_min"))

    def select_target_node(self):     # Plan: where (a node, lib.REMOTE, or None to cancel)
        node, scores = lib.best_node(self.agent, self.agent.target_component,
                                     qos=self.agent.knowledge.get("app_qos"))
        return node
```

- **Metrics**: placeholders `{app}`, `{namespace}`, `{component}`, `{cpu_s}` are
  filled by the agent from the app conf, so a policy works for any application.
  The agent always adds its own metrics (`node_cpu_cores`, `link_rtt_ms`).
- **What the agent does, for every policy**: chooses the component to move (the
  `migrable` components, lowest `priority` first, else the slowest stage), runs
  Contract Net when `select_target_node()` returns `lib.REMOTE`, decides which of
  its nodes it offers to other agents, and explains each move in the event log
  (a policy may set `self.why` to add its own reason).
- **What a policy can read** (`self.agent` is its app's view, see "Several apps"): `self.agent.knowledge` (metric values), `.nodes`
  (`{name: {tier, parent, profile, ...}}`), `.placement` (`{component: node}`),
  `.home` (where each component started), `.arrived` (when it last moved),
  `.components` (the app conf), `.target_component`, and `self.param(name)`.
  Keep state in the policy object (it is recreated when `policy.conf` changes).
- **Helpers** (`policy_lib.py`): `demand`, `free`, `stay_free`, `score`,
  `best_node` (best node of my domain, or REMOTE; optional `need` for the load a
  policy expects), `breach_if_moved`, `go_home_by_cost`, `home_lent`.

### Included

| Policy | When | Where |
|---|---|---|
| `passive` | never | - |
| `reactive` | QoS < `qos_min` for `sustain` checks (default 1) | `best_node`; back home by `return`: `cost` (expected cost, `placement_cost.py`), `rule` (QoS healthy for `return_sustain` checks and the current load fits at home) or `never` |
| `proactive` | P(QoS < `qos_min` within the model's horizon) >= `p_min` (default 0.7) from a decision tree (`model`: .pkl or .json from `ml/train_tree.py`); QoS < `qos_min` as fallback; one move per alarm | `best_node` with the demand at least what the component can use where it is (the load is heading there); return home as `reactive` |

Node scores use `fit = free / (demand x fit_margin)` (default 1.3, at most 1): a
node that fits just barely loses to one with room to spare. `reactive` and
`proactive` share the where and the return, so they differ only in when they act.
Older policies (v0.4-v0.6: `threshold`, `qos_threshold`, `qos_cnp`,
`proactive_trend`, `proactive_tree`) are in `policies/legacy/` and are selected
as `legacy/<name>` to reproduce earlier results.

## Outputs

**Event log**: every event is printed on stdout as one line `MACON_EVENT <json>`
(with `t` in UTC and `run_id`), so a pod's events are collected with `kubectl
logs`; with `RESULTS_DIR` set (compose setups) also to
`$RESULTS_DIR/<RUN_ID>/events.jsonl`. `macon run` writes them to
`results/<run>/agent-<x>/events.jsonl`.

| kind | When | Main fields |
|---|---|---|
| `agent_started` | start | components, primary, namespace, apps (app, namespace, primary, priority, params), metric_source, actuator, label_keys, kube_auth |
| `kubeconfig_loaded` | start and every kubeconfig change | server, nodes |
| `policy_changed` / `metrics_changed` | `policy.conf` / metrics read (one per app) | policy, params, app / metrics, app |
| `migration_planned` | Plan accepted a target | app, component, origin, target, reason, via (`local` / `contract-net`), policy, params |
| `migration_skipped` | Plan found no valid move | app, component, origin, target |
| `migration_deferred` | several apps: another app moves first this cycle | app, component, by (the app that moves), policy |
| `migration_done` / `migration_failed` | after Execute | app, component, origin, target, ready_s, seconds |
| `agent_stopped` | SIGTERM/SIGINT | node (`{app: node}` with several apps), migration_in_flight |
| `cnp_*` | Contract Net | see below |

**OTLP metrics** (to the Collector, then Prometheus; label `run_id`):
`macon_app_placement{continuum_node,component,app,migrable}` (1 where each
component runs), `macon_agent_policy{policy}`, `macon_migrations_total{policy,app,result}`,
`macon_last_migration_seconds{policy,app}` (= `ready_s`), and the Contract Net
series `macon_cnp_messages_total`, `macon_cnp_negotiations_total`,
`macon_cnp_negotiation_seconds`, `macon_cnp_reserved_cores`. They feed the
Grafana dashboards *Scenario run*, *MAS* and *QoS*. On shutdown the agent
reports placement and policy as 0, so a stopped agent leaves no stale series.

## Running as a pod (scenarios, v0.7)

`macon/agents.py` generates the agents of a scenario (`docs/scenario.md`,
section 3) as Kubernetes objects in the namespace `macon-agents`:

| Object | Per | Content |
|---|---|---|
| Deployment `agent-<domain>` | domain | 1 replica, `Recreate`, pinned to the domain's first fog, image `macon-agent:dev` (built from `agent/`, `k3d image import`), or with `images.source: registry` `ghcr.io/marcolo-30/macon-agent@<digest>` (`macon/images.py`) |
| Deployment `agent-<cloud>` | cloud (`cloud_agent: true`) | monitor-only (no components, passive), on its cloud node |
| ConfigMap `agent-<x>-conf` | agent | `app.conf`, `metrics.conf` (from the app plug-in plus node CPU / link RTT), `policy.conf` and the policy's model if any, mounted at `/config` (hot reload still works); a domain with several apps: `apps.conf` plus `app-<app>.conf` / `metrics-<app>.conf` per app (`APPS_CONF=apps.conf`) |
| ServiceAccount `agent-<x>` | agent | in-cluster auth (no kubeconfig) |
| ClusterRole `macon-agents-<scenario>` | scenario | get/list nodes and pods (inventory, placement, hosts' pod check) |
| Role `macon-agent-<x>` in each app namespace | agent with apps | get/list/watch Deployments, patch only the migrable ones |
| Secret `macon-agents-xmpp` | scenario | one random password per XMPP account (`agent_<x>`, dashes as underscores), registered with `ejabberdctl` on every render; never printed |

Each pod gets `PEERS` (all other agents), `OFFER_NODES` (its domain's nodes;
cloud agent: its cloud), `AGENT_NODE`, `RUN_ID`, `RESULTS_DIR=""` (events on
stdout) and the management plane at `host.k3d.internal` (CoreDNS NodeHosts entry
of k3d): Prometheus `:9090`, ejabberd `:5222` (`XMPP_SERVER`; the JID domain stays
`macon.local`), OTel Collector `:4317`. The container runs as UID 1000 with a
read-only root filesystem; requests 50m CPU / 128 Mi, limit 512 Mi.

```bash
python3 -m macon.agents render  scenario.json reactive run1   # Secret values redacted
python3 -m macon.agents build   [image]                        # docker build + k3d image import (local source)
python3 -m macon.agents deploy  scenario.json reactive run1    # register XMPP, apply, wait
python3 -m macon.agents collect scenario.json run1 results/run1  # agent-<x>/events.jsonl + agent.log
python3 -m macon.agents delete  scenario.json                  # objects + XMPP accounts
```

`macon up` and `macon run` call these themselves. A domain agent manages all
the apps of its domain; `agents.per_app.<app>` in the scenario sets an app's
`priority` and `params` (`docs/scenario.md`, section 3).

## Configuration reference

All settings are environment variables. "Checkout" means the agent runs from
the testbed repo (`python agent/agent.py`, or `pip install -e agent/`);
"installed" means the `macon-agent` package (wheel or image). Only the path
defaults differ between them.

| Variable | Default | Meaning |
|---|---|---|
| `XMPP_DOMAIN` | `localhost` | JID domain (`macon.local` in the testbed) |
| `XMPP_SERVER`, `XMPP_PORT` | the JID domain, `5222` | Host and port to connect to (`host.k3d.internal` from a pod) |
| `AGENT_USER`, `AGENT_PASSWORD` | `cluster_agent`, `change-me` | XMPP account |
| `XMPP_ALLOW_PLAIN` | `1` | Allow SASL PLAIN without TLS (the testbed's ejabberd has no TLS) |
| `METRIC_SOURCE` | `prometheus` | Metric source (`backends.py`), or `package.module:Class` implementing `MetricSource.query` |
| `PROMETHEUS_URL`, `METRIC_TIMEOUT_S` | `http://localhost:9090`, `5` | Prometheus source |
| `ACTUATOR` | `nodeselector` | How a component moves (`backends.py`), or `package.module:Class` implementing `Actuator.move` |
| `NODE_NAME_LABEL`, `NODE_TIER_LABEL`, `NODE_PARENT_LABEL`, `NODE_PROFILE_LABEL`, `NODE_TYPE_LABEL` | `continuum/name`, `.../tier`, `.../parent`, `.../profile`, `.../type` | Node label keys of the inventory (nodes without the name label are ignored) |
| `KUBE_AUTH` | `auto` | `auto`: `KUBECONFIG` if set, else the pod's ServiceAccount (in-cluster), else the default kubeconfig (checkout: `infra/.generated/kubeconfig-continuum.yaml`; installed: `~/.kube/config`); or force `kubeconfig` / `incluster` |
| `KUBECONFIG`, `KUBE_SERVER`, `KUBE_CONTEXT` | unset | Kubeconfig (reloaded when it changes) and overrides |
| `OTLP_ENDPOINT`, `METRICS_EXPORT_S`, `OTEL_SERVICE_NAME` | unset (no export), `5`, `macon-agent` | The agent's own metrics |
| `AGENT_CONFIG_DIR` | checkout: `agent/`; installed: the working directory (`/app` in the image) | Where `policy.conf`, `metrics.conf`, `app.conf` live (`/config` in pods) |
| `POLICY_CONF`, `METRICS_CONF`, `APP_CONF` | `policy.conf`, `metrics.conf`, `app.conf` | File names inside `AGENT_CONFIG_DIR` |
| `APPS_CONF` | `apps.conf` | Index of several apps inside `AGENT_CONFIG_DIR`; used when it exists (then `APP_CONF` / `METRICS_CONF` are not) |
| `POLICIES_DIR` | `AGENT_CONFIG_DIR/policies` if it exists, else the bundled `policies/` (`macon_agent.POLICIES_DIR`) | Policy files |
| `APP_NAMESPACE`, `APP_DEPLOYMENT`, `APP_LABEL_SELECTOR` | `apps`, `qos-app`, `app=qos-app` | The managed app when there is no app conf (and its namespace) |
| `AGENT_NODE` | unset | Node an agent without app answers for (cloud agent) |
| `MONITOR_PERIOD_S`, `COOLDOWN_S`, `ROLLOUT_TIMEOUT_S` | `5`, `20`, `180` | MAPE period, pause after a migration, migration timeout |
| `RESULTS_DIR`, `RUN_ID` | checkout: `../results`; installed: `./results`; image: `/results`; and `agent-<UTC time>` | Event log location (empty `RESULTS_DIR`: stdout only) |
| `PEERS`, `OFFER_NODES`, `CNP_*` | unset | Contract Net (below) |

On a cluster other than the testbed, set the label keys, `PROMETHEUS_URL` (or
`METRIC_SOURCE`) and the XMPP server; the rest keeps working. The Contract Net
variables (`PEERS`, `OFFER_NODES`, `CNP_*`) are listed in "Multi-agent
coordination" below.

## Use the agent on your own cluster

The agent does not need the testbed: it needs a Kubernetes cluster, a
Prometheus with the metrics your policy reads, and an XMPP server (ejabberd,
Prosody, ...): the agent always logs in, and several agents negotiate nodes
over it (Contract Net). Nothing is published to PyPI or a registry yet: build
from this directory.

**Install** (Python 3.11 to 3.14, tested with 3.12; spade 4.3.0 uses upstream
`slixmpp`, which has Linux arm64 wheels, so it installs on a Raspberry Pi):

```bash
pip install ./agent              # or: python -m build agent/ && pip install agent/dist/*.whl
pip install './agent[ml]'        # only for a proactive model saved as .pkl (scikit-learn)
macon-agent --help               # also: python -m macon_agent
```

Or build the image: `docker build -t macon-agent:<tag> agent/` (entrypoint
`macon-agent`, UID 1000).

**Nodes**: give each node the agent may use a logical name label (default
`continuum/name`; set `NODE_NAME_LABEL` to reuse one you have, e.g.
`kubernetes.io/hostname`), plus tier and profile labels if your policy reads
them (`NODE_TIER_LABEL`, `NODE_PROFILE_LABEL`). Nodes without the name label are
ignored. The default actuator pins a Deployment by patching its `nodeSelector`
to `<NODE_NAME_LABEL>: <target>`; `ACTUATOR=package.module:Class` replaces it
(`backends.Actuator`), as `METRIC_SOURCE` does for Prometheus.

**RBAC**: get/list nodes (cluster-wide); get/list/watch pods and Deployments in
the app's namespace; patch only the Deployments that may move. A ready example
is `k8s/apps/macon-agent-rbac.yaml` (ServiceAccount `macon-agent` in `apps`;
change the namespace and `resourceNames` to yours). In a pod the agent uses the
ServiceAccount token (in-cluster); outside, `KUBECONFIG`.

**Configuration** (a ConfigMap mounted at `AGENT_CONFIG_DIR`):
- `app.conf`: the components and which may move (section "app.conf").
- `metrics.conf`: queries for your Prometheus (section "metrics.conf"). The
  included policies define `get_required_metrics()` with the testbed apps'
  series (`app_qos`, `app_arrivals_total`, `k8s_pod_cpu_utilization_ratio`);
  on other metrics write a policy with your queries, or one without
  `get_required_metrics()` (then metrics.conf is used). The agent also reads
  `node_cpu_cores` (cores used per logical node) and `link_rtt_ms` (per node
  pair) when present; their `node_label` must hold the logical node name.
- `policy.conf`: `{"policy": "reactive", "params": {...}}`. Your own policy is a
  file `<name>.py` in `POLICIES_DIR` (section "Writing a policy"). `import
  policy_lib` works because importing `macon_agent` puts the package directory
  first on `sys.path`; in the agent process `agent`, `cnp`, `backends`, ... are
  therefore flat module names. `proactive` needs `params.model` (.pkl or .json
  from `ml/train_tree.py`): models are not in the package (the testbed's are in
  `ml/models/`); give an absolute path, e.g. a key of the same ConfigMap
  (`/config/tree.json`).

**Run as a pod**: `examples/agent-pod.yaml` (ConfigMap + Deployment; the XMPP
password comes from a Secret you create, never inline):

```bash
kubectl apply -f k8s/apps/macon-agent-rbac.yaml     # adapted to your namespace and Deployments
kubectl -n apps create secret generic macon-agent-xmpp --from-literal=password="$XMPP_PASSWORD"
kubectl apply -f agent/examples/agent-pod.yaml       # after editing image, URLs and labels
kubectl -n apps logs deploy/macon-agent | grep MACON_EVENT
```

The agent registers its XMPP account if the server allows in-band
registration; otherwise create it first (ejabberd: `ejabberdctl register
<user> <domain> <password>`).

## Multi-agent coordination: Contract Net

Several agents share one cluster: in a scenario, one per domain (`agent-d1` for
fog-1 and its edges, `agent-d2` for fog-2 and its edges) plus `agent-cloud-1`,
which manages no app and offers cloud-1. When a component does not fit in its
own domain, its agent negotiates a node with its peers using FIPA Contract Net,
peer to peer (`cnp.py`). A policy asks for it by returning `lib.REMOTE` from
`select_target_node()`, as `reactive` and `proactive` do through
`policy_lib.best_node`. Enabled only when `PEERS` or `OFFER_NODES` is set
(`macon` always sets them); otherwise the agent never negotiates.

Every agent plays both roles: **initiator** for its own components and
**participant** for the nodes it is responsible for (`OFFER_NODES`). An agent
never offers a node it does not list there.

### Sequence

```
initiator (agent-d1)                    participants (agent-d2, agent-cloud-1)
  policy: QoS low, the component does not fit in my domain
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

The initiator scores the proposals with the same where-score as its own nodes
(`policy_lib.score`): `fit - w_rtt x rtt_peers_ms / 50 - w_cost x tier_cost / 4`,
and accepts the best only if it beats staying. Its own domain is tried first,
with free CPU counted after the reservations it holds for others.

The agent keeps a node for its own app (refuses with `kept_for_own_app`,
`agent.can_offer`) while it is migrating, and while one of its components runs
there with the app QoS below 0.8. Its home node, when its component has left
it, is offered (the component comes back only if there is room). A policy may
define its own `can_offer(node)`. An agent without components (the cloud
agent) offers all its nodes.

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
component_gone`). It needs `list pods` in the holder's namespace (the scenario agents'
ClusterRole allows it); without it the check is skipped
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

**CFP backoff (`policy_lib.best_node`).** After k consecutive negotiations
without award for a component, its next CFP waits `30 s x 2^(k-1)`, capped at
300 s (30, 30, 60, 120, 240, 300, 300 s; argument `cfp_backoff` of
`best_node`); without failures 30 s is still the minimum time between two
CFPs. The backoff ends with an award, or when a peer announces freed capacity
after the last CFP. A CFP is
not sent to a peer known (from its replies) to offer only the node where the
component already runs, or only nodes of tiers it may not use; if no peer is
left, there is no CFP (`cnp_cfp_skipped`).

The legacy policy `legacy/qos_cnp` (v0.6) has the same backoff as params
(`cfp_backoff_s`, `cfp_backoff_factor`, `cfp_backoff_max_s`) plus `demand_headroom`,
`lend_home` and `local_min_fit`.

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

`tests/test_agentconf.py`: the settings and their defaults (checkout vs installed).
`tests/test_cnp.py` (no Kubernetes): pure logic, the legacy `qos_cnp` where, and
three SPADE agents over the testbed's ejabberd (best proposal accepted, others
rejected, INFORM/RELEASE, two concurrent 2.7-core CFPs for the 4-core cloud,
TTL expiry, late PROPOSE). `tests/test_cnp_robust.py` (no XMPP, no
Kubernetes: stub agents on an in-memory bus that dispatches like SPADE): lease
renewal and expiry, adoption after a host restart, pod check, release on stop
(holder, host, open negotiation), no CFP to peers offering only the origin,
the backoff and its resets, message templates, narration.
`tests/test_multiapp.py` (no XMPP, no Kubernetes: the real agent and its MAPE
behaviours on a fake cluster, metric source and actuator): two apps in one
agent (both monitored, one migration per cycle, priority and QoS order, no
starvation, capacity across apps, Contract Net offers counting all apps,
per-app params) and the single-app layout. In the agent image:

```bash
docker run --rm --network host -u 1000:1000 -v "$PWD/agent:/w:ro" -w /w \
  --entrypoint python macon-agent:latest -m unittest discover -s tests -v
```

## Earlier setups: the agent in docker compose (v0.4-v0.6)

Before scenarios, the agent ran as a compose service of the management plane
with a kubeconfig. These setups are kept to reproduce the earlier results; they
use the confs in this folder and the `legacy/` policies.

| Setup | Commands | Notes |
|---|---|---|
| One agent, `qos-app` (v0.4) | `make agent-up`, `make agent-logs`, `make agent-stop`; `make experiment RUN=cmp POLICY=legacy/threshold PARAMS='{...}' PROFILE=onoff-long SEEDS="1 2 3"`, `make compare A=<run> B=<run>` | ServiceAccount `macon-agent` (`k8s/apps/macon-agent-rbac.yaml`, `make apps-up`); kubeconfig written by `scripts/agent-kubeconfig.sh` to `workloads/.generated/` (never printed). `make experiment` resets the testbed before every run and writes `policy.conf`. |
| Onco pipeline (v0.5) | `app-onco.conf`, `metrics-onco.conf`, policy `legacy/qos_threshold` | The pipeline is deployed with `scripts/onco-up.sh`; see `apps/onco-pipeline/DESIGN.md`. |
| Two hospitals, Contract Net (v0.6) | `make mas-up RUN=mas001 [POLICY=legacy/qos_cnp]`, `make mas-logs`, `make mas-stop`, `make mas-clean` | Compose services `agent-a`, `agent-b`, `agent-cloud` (profile `mas`): confs `app-onco-{a,b}.conf`, `metrics-onco-{a,b}.conf`, `app-cloud.conf`; RBAC `k8s/apps/macon-agent-rbac-hosp-{a,b}.yaml` and `-cloud.yaml`; `scripts/mas-agents.sh` writes kubeconfigs and `policy-*.conf` and registers the XMPP accounts. |

In compose the agent runs as the host user, mounts `agent/` read-only as
`/config`, `results/` as `/results` and `workloads/.generated/` as `/kube`, and
reaches the cluster at `https://k3d-continuum-serverlb:6443` on the
`macon_default` network. In these setups the agents' messages do not cross the
emulated links (they run outside the cluster).

## Limitations

- An agent moves one component at a time, across all the apps it manages (the
  others wait for the next cycle after the cooldown).
- The `own_cpu_cores` query of the included policies is per namespace: apps of
  one agent should have their own namespaces (scenarios do: `app-<name>`).
- A migration recreates the pod; its state is not transferred (the app models
  the restore time from `state_mib`).
- Contract Net is peer to peer; a hierarchical manager is future work.
