"""MACON agent for the continuum testbed (v0.4.0, steps 4.1 and 4.2).

One agent, one application. MAPE loop: Monitor -> Analyze -> Plan -> Execute.

* 4.1  Monitor: node inventory (from node labels) + metrics from Prometheus.
* 4.2  Execute: moves the application by changing its Deployment nodeSelector
       to the logical node name (label continuum/name) and waits for the rollout.

Policies and metrics are hot-reloaded from policy.conf and metrics.conf.
Node label keys, metric source, actuator, Kubernetes credentials (kubeconfig or
in-cluster ServiceAccount) and XMPP server are configurable (agentconf.py,
backends.py); the defaults are the testbed's.
"""
import asyncio
import datetime
import importlib.util
import json
import os
import signal
import time

import spade
from kubernetes import client, config
from spade.behaviour import OneShotBehaviour, PeriodicBehaviour

import agentconf  # settings from the environment (agent/agentconf.py)
import backends   # metric source and actuator (agent/backends.py)
import cnp       # Contract Net between agents (agent/cnp.py)
import narrate   # plain-language sentence per event (agent/narrate.py)

HERE = os.path.dirname(os.path.abspath(__file__))


EVENTS = {"file": None, "run_id": None, "agent": None}   # agent: for the plain-language "text"


EVENT_HOOKS = []


def open_event_log():
    """Append events to $RESULTS_DIR/<RUN_ID>/events.jsonl (one JSON object per line).

    Every event is also printed on stdout as "MACON_EVENT <json>" (kubectl logs).
    RESULTS_DIR set but empty, or not writable: stdout only. Returns the run
    directory or None.
    """
    run_id = os.environ.get("RUN_ID") or (
        "agent-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S"))
    EVENTS["run_id"] = run_id
    results_dir = agentconf.events_dir(os.environ, HERE)
    if results_dir is None:
        return None
    run_dir = os.path.join(results_dir, run_id)
    try:
        os.makedirs(run_dir, exist_ok=True)
        EVENTS["file"] = open(os.path.join(run_dir, "events.jsonl"), "a", encoding="utf-8")
    except OSError as e:
        print(f"[event] events.jsonl not writable ({e!r}): stdout only")
        return None
    return run_dir


def log_event(kind, **fields):
    """Structured event: printed and, if open, appended to events.jsonl."""
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    agent = EVENTS["agent"]
    extra = {}
    if kind == "migration_planned":                 # remembered for the done/failed event
        EVENTS["last_plan"] = {"via": fields.get("via"), "summary": fields.get("summary")}
    elif kind in ("migration_done", "migration_failed") and EVENTS.get("last_plan"):
        extra.update({k: v for k, v in EVENTS["last_plan"].items() if v})
    try:
        me = narrate.agent_name(os.environ.get("AGENT_USER"))
        nodes = agent.nodes if agent else {}
        text = narrate.describe(kind, {**fields, **extra}, me, nodes)
        extra.update(narrate.columns(kind, {**fields, **extra}, me, nodes))
    except Exception as e:
        text = None
        print(f"[event] narrate error: {e!r}")
    if text:
        extra["text"] = text
    line = json.dumps({"t": now, "run_id": EVENTS["run_id"], "kind": kind, **fields, **extra},
                      default=str)
    print("MACON_EVENT " + line, flush=True)
    for hook in EVENT_HOOKS:              # e.g. Telemetry counts Contract Net events
        try:
            hook(kind, fields)
        except Exception as e:
            print(f"[event] hook error: {e!r}")
    if EVENTS["file"]:
        EVENTS["file"].write(line + "\n")
        EVENTS["file"].flush()


class Telemetry:
    """Agent metrics over OTLP -> Collector -> Prometheus (labels: run_id, service_name).

    macon_app_placement{continuum_node,component,app,migrable}  1 where each component runs, 0 elsewhere
    macon_agent_policy{policy}           1 for the active policy
    macon_migrations_total{policy,result}  result = ok | failed
    macon_last_migration_seconds{policy}   duration of the last successful migration
    Contract Net (MAS), from the cnp_* events:
    macon_cnp_messages_total{dir,performative}        messages sent (out) / received (in)
    macon_cnp_negotiations_total{result}               award | no_award (as initiator)
    macon_cnp_negotiation_seconds                      CFP -> decision time (histogram)
    macon_cnp_reserved_cores{continuum_node,state}     proposed | accepted | occupied (as host)
    Without OTLP_ENDPOINT every call is a no-op.
    """

    def __init__(self, agent):
        self.agent = agent
        self.provider = None
        self.stopped = False   # last export on shutdown reports 0 everywhere
        endpoint = os.environ.get("OTLP_ENDPOINT")
        if endpoint:
            from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
            from opentelemetry.sdk.metrics import MeterProvider
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
            from opentelemetry.sdk.resources import Resource
            reader = PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=endpoint, insecure=True),
                export_interval_millis=int(float(os.environ.get("METRICS_EXPORT_S", "5")) * 1000))
            # OTEL_SERVICE_NAME tells apart several agents in one run (MAS).
            resource = Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME") or "macon-agent",
                                        "run_id": EVENTS["run_id"] or ""})
            self.provider = MeterProvider(resource=resource, metric_readers=[reader])
            meter = self.provider.get_meter("macon-agent")
        else:
            from opentelemetry.metrics import NoOpMeter
            meter = NoOpMeter("macon-agent")

        meter.create_observable_gauge(
            "macon_app_placement", callbacks=[self._placement],
            description="1 on the node where the application runs, 0 on the others")
        meter.create_observable_gauge(
            "macon_agent_policy", callbacks=[self._policy],
            description="1 for the active policy")
        self.migrations = meter.create_counter(
            "macon_migrations", description="Migrations executed by the agent")
        self.last_duration = meter.create_gauge(
            "macon_last_migration_seconds", unit="",
            description="Seconds from the nodeSelector patch to the app Ready on the target")
        self.cnp_messages = meter.create_counter(
            "macon_cnp_messages", description="Contract Net messages by direction and performative")
        self.cnp_negotiations = meter.create_counter(
            "macon_cnp_negotiations", description="Contract Net negotiations led by this agent")
        self.cnp_seconds = meter.create_histogram(
            "macon_cnp_negotiation_seconds", unit="",
            description="Seconds from the CFP to the award decision")
        meter.create_observable_gauge(
            "macon_cnp_reserved_cores", callbacks=[self._reserved],
            description="Cores reserved on my nodes for other agents, by state")
        # Start every series at 0 so Prometheus increase() also counts the first one.
        for direction in ("in", "out"):
            for perf in ("cfp", "propose", "refuse", "accept-proposal", "reject-proposal",
                         "inform", "failure", "release"):
                self.cnp_messages.add(0, {"dir": direction, "performative": perf})
        for result in ("award", "no_award"):
            self.cnp_negotiations.add(0, {"result": result})
        EVENT_HOOKS.append(self.on_event)

    def on_event(self, kind, fields):
        if kind == "cnp_msg":
            self.cnp_messages.add(1, {"dir": fields.get("dir", ""),
                                      "performative": fields.get("performative", "")})
        elif kind in ("cnp_award", "cnp_no_award"):
            self.cnp_negotiations.add(1, {"result": kind[4:]})
            if fields.get("negotiation_s") is not None:
                self.cnp_seconds.record(float(fields["negotiation_s"]))

    def _reserved(self, options):
        from opentelemetry.metrics import Observation
        c = getattr(self.agent, "cnp", None)
        if not c or self.stopped:
            return []
        return [Observation(c.reservations.cores(node, (state,)),
                            {"continuum_node": node, "state": state})
                for node in c.offer_nodes for state in ("proposed", "accepted", "occupied")]

    def _placement(self, options):
        from opentelemetry.metrics import Observation
        agent = self.agent
        return [Observation(1 if agent.placement.get(comp) == name and not self.stopped else 0,
                            {"continuum_node": name, "component": comp,
                             "app": getattr(agent, "app_name", "") or "",
                             "migrable": "true" if agent.components[comp].get("migrable") else "false"})
                for comp in agent.components for name in agent.nodes]

    def _policy(self, options):
        from opentelemetry.metrics import Observation
        return [Observation(0 if self.stopped else 1, {"policy": self.agent.policy_name})]

    def policy_changed(self, policy):
        # Start both counters at 0 so Prometheus increase() sees the first migration.
        for result in ("ok", "failed"):
            self.migrations.add(0, {"policy": policy, "result": result})

    def migration(self, policy, ok, seconds):
        self.migrations.add(1, {"policy": policy, "result": "ok" if ok else "failed"})
        if ok:
            self.last_duration.set(seconds, {"policy": policy})

    def shutdown(self):
        # A stopped agent must not leave "app on <node> = 1" behind: the final
        # export (flushed by shutdown) reports placement and policy as 0.
        self.stopped = True
        if self.provider:
            self.provider.shutdown()


def to_float(value):
    """Prometheus returns strings; NaN (e.g. empty histogram) becomes None."""
    number = float(value)
    return None if number != number else number


def fmt(value):
    if isinstance(value, dict):
        return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in value.items()}
    return round(value, 3) if isinstance(value, float) else value


# --- Policies ---------------------------------------------------------------

class Policy:
    """The user's interface to the agent. Policy files in policies/ define
    `CustomPolicy(Policy)` (`Policy` is injected, no import needed) with the three
    functions of the MACON paper; monitoring and execution stay in the agent:

      get_required_metrics()  {name: PromQL | {"query", "type", "node_label"}}: what the
                              Monitor queries. Placeholders filled from the app conf:
                              {app}, {namespace}, {component}, {cpu_s}. None = use
                              metrics.conf (older policies).
      should_migrate()        Analyze: does the current state need a migration?
      select_target_node()    Plan: where to move self.agent.target_component.

    The agent decides which component to move (app conf: migrable, priority), negotiates
    with other agents when select_target_node() returns policy_lib.REMOTE, decides which
    of its nodes it offers to them, and explains each decision. A policy may set
    `self.why` (text) to add its own reason. Helpers for policies: agent/policy_lib.py.
    `self.params` holds the "params" object from policy.conf. Node names are logical.
    """
    params = {}
    why = ""

    def __init__(self, agent):
        self.agent = agent

    def param(self, name, default=None):
        return self.params.get(name, getattr(self, "DEFAULTS", {}).get(name, default))

    def get_required_metrics(self):
        return None

    def should_migrate(self):
        raise NotImplementedError

    def select_target_node(self):
        """Where to move self.agent.target_component."""
        raise NotImplementedError


class PassivePolicy(Policy):
    def should_migrate(self):
        return False

    def select_target_node(self):
        return None


# --- Behaviours -------------------------------------------------------------

class MonitorBehaviour(PeriodicBehaviour):

    # Kubernetes: where does each component run now? {component: k8s node name}
    def get_placement(self):
        return {c: self.get_pod_node(spec["selector"]) for c, spec in self.agent.components.items()}

    def get_pod_node(self, selector):
        agent = self.agent
        pods = client.CoreV1Api().list_namespaced_pod(
            namespace=agent.namespace, label_selector=selector
        ).items
        live = [p for p in pods if p.metadata.deletion_timestamp is None and p.spec.node_name]
        ready = [p for p in live
                 if any(c.type == "Ready" and c.status == "True" for c in (p.status.conditions or []))]
        pool = ready or live
        if not pool:
            return None
        return max(pool, key=lambda p: p.metadata.creation_timestamp).spec.node_name

    # policy.conf: {"policy": "<file in policies/ without .py>", "params": {...}}
    def check_for_policy_change(self):
        agent = self.agent
        try:
            raw = ""   # no policy.conf (it is git-ignored) -> passive
            if os.path.exists(agent.policy_conf_path):
                with open(agent.policy_conf_path, "r", encoding="utf-8") as f:
                    raw = f.read().strip()
            conf = json.loads(raw) if raw else {}
            name = (conf.get("policy") or "").removesuffix(".py")
            params = conf.get("params") or {}

            if name:
                path = os.path.join(agent.policies_dir, f"{name}.py")
                signature = (name, json.dumps(params, sort_keys=True), os.path.getmtime(path))
            else:
                signature = ("", "", 0)
            if signature == agent.policy_signature:
                return

            if name:
                spec = importlib.util.spec_from_file_location(f"macon_policy_{name.replace('/', '_')}", path)
                module = importlib.util.module_from_spec(spec)
                module.Policy = Policy
                spec.loader.exec_module(module)
                new_policy = module.CustomPolicy(agent)
            else:
                new_policy = PassivePolicy(agent)
            new_policy.params = params

            agent.policy = new_policy
            agent.policy_name = name or "passive"
            agent.policy_signature = signature
            agent.telemetry.policy_changed(agent.policy_name)
            log_event("policy_changed", policy=name or "passive", params=params)
        except Exception as e:
            # The previous policy stays active.
            print(f"[Monitor] ❌ Error cargando policy: {e}")

    # Metrics: the policy's get_required_metrics() (placeholders filled from the app conf)
    # plus the agent's own; a policy without it uses metrics.conf:
    # {"name": {"query": "promql", "type": "scalar|per_node", "node_label": "..."}}
    def check_for_metrics_change(self):
        agent = self.agent
        try:
            wanted = agent.policy.get_required_metrics()
        except Exception as e:
            print(f"[Monitor] ❌ get_required_metrics: {e!r}")
            wanted = None
        if wanted is not None:
            metrics = {**agent.own_metrics(), **{n: agent.fill(q) for n, q in wanted.items()}}
            if metrics != agent.active_metrics:
                agent.active_metrics = metrics
                agent.current_metrics_mtime = -1.0           # metrics.conf no longer in use
                log_event("metrics_changed", metrics=list(metrics), source="policy")
            return
        try:
            mtime = os.path.getmtime(agent.metrics_conf_path)
            if mtime == agent.current_metrics_mtime:
                return
            with open(agent.metrics_conf_path, "r", encoding="utf-8") as f:
                agent.active_metrics = json.load(f)
            agent.current_metrics_mtime = mtime
            log_event("metrics_changed", metrics=list(agent.active_metrics))
        except Exception as e:
            print(f"[Monitor] ❌ Error cargando metrics.conf: {e}")

    async def fetch_metrics(self):
        agent = self.agent
        metrics = agent.active_metrics
        if not metrics:
            return
        answers = await agent.metric_source.query(metrics)   # None = failed, [] = empty
        for name, cfg in metrics.items():
            results = answers.get(name)
            if not results:
                agent.knowledge[name] = None
                continue
            if cfg.get("type", "scalar") == "per_node":
                # node_label: one label (key = its value) or a list (key = "v1->v2")
                labels = cfg.get("node_label", "continuum_node")
                labels = [labels] if isinstance(labels, str) else labels
                agent.knowledge[name] = {
                    "->".join(r["metric"][l] for l in labels): to_float(r["value"])
                    for r in results if all(r["metric"].get(l) for l in labels)
                }
            else:
                agent.knowledge[name] = to_float(results[0]["value"])

    async def run(self):
        agent = self.agent
        self.check_for_policy_change()
        self.check_for_metrics_change()

        loop = asyncio.get_running_loop()
        try:
            # make cluster-up regenerates the kubeconfig (new port and credentials).
            await loop.run_in_executor(None, agent.load_kube)
        except Exception as e:
            print(f"[Monitor] ❌ Kubernetes credentials not usable "
                  f"({agent.kubeconfig_path or agent.kube_mode}): {e!r}")
            return
        try:
            placement = await loop.run_in_executor(None, self.get_placement)
            if any(k and k not in agent.k8s_to_logical for k in placement.values()):
                await loop.run_in_executor(None, agent.refresh_inventory)
            agent.placement = {c: agent.k8s_to_logical.get(k, k) for c, k in placement.items() if k}
            now = time.monotonic()
            for c, where in agent.placement.items():
                agent.home.setdefault(c, where)               # where it started: its home
                if where != agent.last_seen.get(c):
                    if agent.last_seen.get(c) is not None:
                        agent.arrived[c] = now                # moved since the last cycle
                    agent.last_seen[c] = where
            agent.current_node = (agent.placement.get(agent.primary, "unknown") if agent.components
                                  else agent.agent_node or "none")
        except Exception as e:
            print(f"[Monitor] ❌ Error leyendo el pod: {e!r}")
            return

        await self.fetch_metrics()
        shown = {k: fmt(v) for k, v in agent.knowledge.items() if k != "target_node"}
        where = (agent.current_node if len(agent.components) <= 1 else agent.placement)
        print(f"[Monitor] node={where} | {shown}")


class AnalyzeBehaviour(PeriodicBehaviour):
    async def run(self):
        agent = self.agent
        if agent.migration_in_flight or agent.current_node == "unknown" or not agent.components:
            return                       # no app to manage: Analyze (and so Plan/Execute) is null
        try:
            if agent.policy.should_migrate():
                agent.migration_in_flight = True
                agent.add_behaviour(PlanBehaviour())
        except Exception as e:
            print(f"[Analyze] ❌ Error en la policy: {e!r}")


class PlanBehaviour(OneShotBehaviour):
    async def run(self):
        agent = self.agent
        component, target, reason, via = None, None, None, "local"
        try:
            legacy = getattr(agent.policy, "select_component", None)
            component = legacy() if legacy else agent.choose_component()   # what (agent)
            agent.target_component = component
            if component in agent.components and agent.components[component].get("migrable", True):
                target = agent.policy.select_target_node()               # where
                if target == cnp.REMOTE:      # outside my site: Contract Net with PEERS
                    via = "contract-net"
                    request = (agent.policy.cnp_request(component) if hasattr(agent.policy, "cnp_request")
                               else agent.cnp_request(component))
                    agent.last_cfp[component] = time.monotonic()
                    target = (await agent.cnp.negotiate(self, request) if agent.cnp else None)
            if target:
                legacy = getattr(agent.policy, "get_reason", None)
                reason = legacy(target) if legacy else agent.explain(component, target)
        except Exception as e:
            print(f"[Plan] ❌ Error en la policy: {e!r}")

        origin = agent.placement.get(component)
        if not target or target == origin or target not in agent.nodes:
            print(f"[Plan] No valid move (component={component!r}, target={target!r}). Abortando.")
            log_event("migration_skipped", component=component, origin=origin, target=target,
                      policy=agent.policy_name)
            if agent.cnp and target:   # free a node awarded by Contract Net
                await agent.cnp.after_migration(self, component, origin, target, False)
            agent.migration_in_flight = False
            return

        agent.knowledge["target_node"] = target
        log_event("migration_planned", component=component, origin=origin, target=target,
                  reason=reason, summary=getattr(agent.policy, "summary", None), via=via,
                  policy=agent.policy_name,
                  params=getattr(agent.policy, "params", {}))
        agent.add_behaviour(ExecuteBehaviour())


class ExecuteBehaviour(OneShotBehaviour):
    def migrate(self, target, component):
        """Blocking: the actuator (default: nodeSelector patch + rollout wait).
        Returns (ok, ready_s, seconds)."""
        agent = self.agent
        return agent.actuator.move(agent.namespace, agent.components[component], target,
                                   agent.nodes[target], agent.rollout_timeout_s)

    async def run(self):
        agent = self.agent
        target = agent.knowledge.get("target_node")
        component = agent.target_component
        origin = agent.placement.get(component)
        try:
            ok, ready_s, seconds = await asyncio.get_running_loop().run_in_executor(
                None, self.migrate, target, component)
        except Exception as e:
            print(f"[Execute] ❌ {e!r}")
            ok, ready_s, seconds = False, None, None

        rnd = lambda x: None if x is None else round(x, 1)
        agent.telemetry.migration(agent.policy_name, ok, ready_s)
        # ready_s: new pod Ready on the target; seconds: old pod gone too
        if ok:
            agent.placement[component] = target
            if component == agent.primary:
                agent.current_node = target
            log_event("migration_done", component=component, origin=origin, target=target,
                      ready_s=rnd(ready_s), seconds=rnd(seconds))
        else:
            log_event("migration_failed", component=component, origin=origin, target=target,
                      ready_s=rnd(ready_s), seconds=rnd(seconds))
        if agent.cnp:   # INFORM done / FAILURE to the new host, RELEASE to the old one
            try:
                await agent.cnp.after_migration(self, component, origin, target, ok)
            except Exception as e:
                print(f"[Execute] ❌ Contract Net: {e!r}")

        try:
            await asyncio.sleep(agent.cooldown_s)
        finally:
            agent.migration_in_flight = False


# MAPE behaviours take no messages (Contract Net has its own behaviours and
# templates); without a template SPADE would copy every message into them.
for _mape in (MonitorBehaviour, AnalyzeBehaviour, PlanBehaviour, ExecuteBehaviour):
    _mape.match = cnp.receives_nothing


# --- Agent ------------------------------------------------------------------

class ClusterAgent(spade.agent.Agent):
    async def _async_connect(self):
        # The testbed's ejabberd has no TLS. slixmpp refuses every SASL mechanism
        # without encryption (verify_security=False does not change that), and
        # ejabberd rejects SCRAM without TLS ("Invalid channel binding").
        # So allow PLAIN, only on the isolated macon_default network.
        xmpp = agentconf.xmpp(os.environ)
        if xmpp["allow_plain"]:
            self.client["feature_mechanisms"].config["unencrypted_plain"] = True
        # SPADE connects to the JID's domain. XMPP_SERVER/XMPP_PORT connect
        # elsewhere (e.g. host.k3d.internal from a pod) keeping the JID domain.
        connect = self.client.connect
        self.client.connect = lambda host=None, port=None, **kw: connect(
            host=xmpp["server"], port=xmpp["port"], **kw)
        await super()._async_connect()

    def load_components(self, path):
        """{name: {deployment, selector, migrable, tiers}} from app.conf, or the single app."""
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                conf = json.load(f)
            self.app_name = conf.get("name", "")
            comps = conf["components"]
            for name, spec in comps.items():
                spec.setdefault("deployment", name)
                spec.setdefault("selector", f"app={spec['deployment']}")
                spec.setdefault("migrable", False)
            return comps
        self.app_name = self.deployment
        return {"app": {"deployment": self.deployment, "selector": self.pod_label_selector,
                        "migrable": True}}

    def refresh_inventory(self):
        """Logical node inventory from the node labels (NODE_*_LABEL, default continuum/*)."""
        nodes = {}
        for n in client.CoreV1Api().list_node().items:
            info = agentconf.node_from_labels(n.metadata.labels, self.label_keys)
            if not info:  # no logical name, e.g. the control plane
                continue
            name = info.pop("name")
            nodes[name] = {"k8s_name": n.metadata.name, **info}
        self.nodes = nodes
        self.k8s_to_logical = {v["k8s_name"]: k for k, v in nodes.items()}

    def load_kube(self):
        """(Re)load the kubeconfig when the file changes. Returns True if reloaded.

        In a pod without KUBECONFIG: the ServiceAccount token (in-cluster), loaded
        once; the client re-reads the rotated token by itself.
        KUBE_SERVER overrides the API address: the generated kubeconfig points to
        https://0.0.0.0:<port>, which only works from the WSL host. Inside the
        macon_default network use https://k3d-continuum-serverlb:6443.
        """
        cfg = client.Configuration()
        if self.kube_mode == "incluster":
            if self.kubeconfig_mtime is not None:
                return False
            config.load_incluster_config(client_configuration=cfg)
            mtime = "incluster"
        else:
            mtime = os.path.getmtime(self.kubeconfig_path)
            if mtime == self.kubeconfig_mtime:
                return False
            config.load_kube_config(config_file=self.kubeconfig_path,
                                    context=os.environ.get("KUBE_CONTEXT") or None,
                                    client_configuration=cfg)
        server = os.environ.get("KUBE_SERVER")
        if server:
            cfg.host = server
        client.Configuration.set_default(cfg)
        self.refresh_inventory()
        self.kubeconfig_mtime = mtime
        log_event("kubeconfig_loaded", server=cfg.host, nodes=sorted(self.nodes))
        return True

    # --- what the agent does for every policy ------------------------------------
    def own_metrics(self):
        """Metrics the agent always reads (node CPU and link RTT: placement and MAS)."""
        return {
            "node_cpu_cores": {"query": "k8s_node_cpu_utilization_ratio", "type": "per_node",
                               "node_label": self.label_keys.get("name_metric", "continuum_node")},
            "link_rtt_ms": {"query": "histogram_quantile(0.5, sum by (le, continuum_node, peer_node) "
                                     "(rate(netprobe_rtt_seconds_bucket[1m]))) * 1000",
                            "type": "per_node", "node_label": ["continuum_node", "peer_node"]},
        }

    def fill(self, metric):
        """A policy metric with {app} {namespace} {component} {cpu_s} replaced (PromQL
        has braces, so this is a plain replace, not str.format)."""
        cfg = {"query": metric, "type": "scalar"} if isinstance(metric, str) else dict(metric)
        spec = self.components.get(self.primary, {}) if self.primary else {}
        for key, value in (("{app}", getattr(self, "app_name", "") or ""), ("{namespace}", self.namespace),
                           ("{component}", self.primary or ""), ("{cpu_s}", str(spec.get("cpu_s", 0)))):
            cfg["query"] = cfg["query"].replace(key, value)
        return cfg

    def choose_component(self):
        """What to move: the migrable component with the lowest `priority` in the app
        conf; among equals, the one whose stage time grew most (stage_s), else the first."""
        moving = [c for c, s in self.components.items() if s.get("migrable")]
        if not moving:
            return self.primary
        best = min(self.components[c].get("priority", 1_000_000) for c in moving)
        tied = [c for c in moving if self.components[c].get("priority", 1_000_000) == best]
        stages = self.knowledge.get("stage_s") or {}
        if len(tied) > 1 and isinstance(stages, dict) and stages:
            return max(tied, key=lambda c: stages.get(c) or 0.0)
        return tied[0]

    def can_offer(self, node):
        """Contract Net, participant side: may another agent use this node of mine?
        Not while I migrate; not while my app needs it (QoS low and a component of mine
        runs there); yes when my component left it (it comes back only if there is room)."""
        if self.migration_in_flight:
            return False
        if any(self.home.get(c) == node and self.placement.get(c) != node for c in self.components):
            return True
        qos = self.knowledge.get("app_qos")
        mine = any(self.placement.get(c) == node for c in self.components)
        return not (mine and qos is not None and qos < 0.8)

    def cnp_request(self, component):
        """The CFP for `component` when the policy chose REMOTE."""
        import policy_lib
        spec = self.components[component]
        return {"component": component, "demand_cores": round(policy_lib.demand(self, component), 3),
                "state_mib": spec.get("state_mib"), "tiers": spec.get("tiers"),
                "origin": self.placement.get(component), "peer_nodes": policy_lib.peers_of(self, component),
                "namespace": self.namespace, "selector": spec.get("selector"),
                "weights": policy_lib.WEIGHTS, "min_score": getattr(self, "cfp_min_score", None)}

    def explain(self, component, target):
        """The reason of a migration, in words: what was seen and what was decided."""
        qos = self.knowledge.get("app_qos")
        here = self.placement.get(component)
        bits = [f"{self.policy_name}"]
        if qos is not None:
            bits.append(f"app QoS {qos:.2f}")
        if getattr(self.policy, "why", ""):
            bits.append(self.policy.why)
        bits.append(f"{component}: {here} -> {target}" + (" (home)" if self.home.get(component) == target else ""))
        return "; ".join(bits)

    async def setup(self):
        env = os.environ.get
        self.knowledge = {}
        self.migration_in_flight = False
        self.current_node = "unknown"
        self.nodes = {}
        self.k8s_to_logical = {}

        self.label_keys = agentconf.node_label_keys(os.environ)
        source = agentconf.metric_source(os.environ)
        self.prometheus_url = source["url"]
        self.metric_source = agentconf.load_plugin(source["kind"], backends.METRIC_SOURCES)(source)
        act = agentconf.actuator(os.environ)
        self.actuator = agentconf.load_plugin(act["kind"], backends.ACTUATORS)(act)
        self.namespace = env("APP_NAMESPACE", "apps")
        self.deployment = env("APP_DEPLOYMENT", "qos-app")
        self.pod_label_selector = env("APP_LABEL_SELECTOR", "app=qos-app")
        self.cooldown_s = float(env("COOLDOWN_S", "20"))
        self.rollout_timeout_s = float(env("ROLLOUT_TIMEOUT_S", "180"))
        self.kube_mode, self.kubeconfig_path = agentconf.kube_auth(os.environ, HERE)
        self.kubeconfig_mtime = None

        # Hot-reloaded files. In the container the host's agent/ dir is mounted here.
        config_dir = env("AGENT_CONFIG_DIR", HERE)
        # Policies: POLICIES_DIR, else <config dir>/policies, else the ones in the image.
        self.policies_dir = env("POLICIES_DIR") or next(
            (d for d in (os.path.join(config_dir, "policies"), os.path.join(HERE, "policies"))
             if os.path.isdir(d)), os.path.join(config_dir, "policies"))
        self.policy_conf_path = os.path.join(config_dir, env("POLICY_CONF") or "policy.conf")
        self.metrics_conf_path = os.path.join(config_dir, env("METRICS_CONF") or "metrics.conf")
        # app.conf (optional): the application's components. Without it, one
        # component from APP_DEPLOYMENT / APP_LABEL_SELECTOR (qos-app).
        self.components = self.load_components(os.path.join(config_dir, env("APP_CONF") or "app.conf"))
        # No components (e.g. the cloud agent): monitor-only, Analyze/Plan/Execute do nothing.
        moving = sorted((c for c, s in self.components.items() if s.get("migrable", True)),
                        key=lambda c: self.components[c].get("priority", 1_000_000))
        self.primary = moving[0] if moving else next(iter(self.components), None)
        # Node this agent answers for when it manages no app (AGENT_NODE, e.g. cloud-1).
        self.agent_node = env("AGENT_NODE", "")
        self.placement = {}
        self.home, self.last_seen, self.arrived, self.last_cfp = {}, {}, {}, {}
        self.target_component = self.primary
        self.policy = PassivePolicy(self)
        self.policy_name = "passive"
        self.policy_signature = None
        self.telemetry = Telemetry(self)
        EVENTS["agent"] = self
        self.active_metrics = {}
        self.current_metrics_mtime = 0.0
        # Contract Net (multi-agent): only with PEERS or OFFER_NODES set.
        self.cnp = cnp.ContractNet.from_env(self, log_event)
        if self.cnp:
            self.cnp.start()

        log_event("agent_started", components=self.components, primary=self.primary,
                  deployment=self.deployment, namespace=self.namespace,
                  prometheus=self.prometheus_url, metric_source=source["kind"],
                  actuator=act["kind"], label_keys=self.label_keys,
                  kube_auth=self.kube_mode,
                  kubeconfig=self.kubeconfig_path if self.kube_mode == "kubeconfig" else None,
                  config_dir=config_dir, policies_dir=self.policies_dir)
        try:
            await asyncio.get_running_loop().run_in_executor(None, self.load_kube)
        except Exception as e:
            # Not fatal: Monitor retries every cycle (e.g. cluster still being created).
            print(f"[Agent] ⚠️  Kubeconfig not usable yet: {e!r}")

        period = float(env("MONITOR_PERIOD_S", "5"))
        self.add_behaviour(MonitorBehaviour(period=period))
        self.add_behaviour(AnalyzeBehaviour(
            start_at=datetime.datetime.now() + datetime.timedelta(seconds=period),
            period=period,
        ))


async def main():
    run_dir = open_event_log()
    print(f"Events -> {run_dir}/events.jsonl" if run_dir else "Events -> stdout only (MACON_EVENT)")

    # docker stop sends SIGTERM; Ctrl+C sends SIGINT. Both stop the agent cleanly.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    xmpp = agentconf.xmpp(os.environ)
    jid = xmpp["jid"]
    agent = ClusterAgent(jid, xmpp["password"], port=xmpp["port"], verify_security=False)
    await agent.start(auto_register=True)
    print(f"Agent running as {jid} (server {xmpp['server']}:{xmpp['port']}). "
          "Stop with Ctrl+C or docker stop.")
    while agent.is_alive() and not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except asyncio.TimeoutError:
            pass
    await agent.stop()
    agent.telemetry.shutdown()
    log_event("agent_stopped", node=agent.current_node,
              migration_in_flight=agent.migration_in_flight)
    if EVENTS["file"]:
        EVENTS["file"].close()
    print("Agent stopped.")


if __name__ == "__main__":
    asyncio.run(main())
