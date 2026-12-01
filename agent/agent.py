"""MACON agent for the continuum testbed (v0.4.0, steps 4.1 and 4.2).

One agent, one application. MAPE loop: Monitor -> Analyze -> Plan -> Execute.

* 4.1  Monitor: node inventory (from node labels) + metrics from Prometheus.
* 4.2  Execute: moves the application by changing its Deployment nodeSelector
       to the logical node name (label continuum/name) and waits for the rollout.

Policies and metrics are hot-reloaded from policy.conf and metrics.conf.
"""
import asyncio
import datetime
import importlib.util
import json
import os
import signal
import time

import httpx
import spade
from kubernetes import client, config
from spade.behaviour import OneShotBehaviour, PeriodicBehaviour

import cnp       # Contract Net between agents (agent/cnp.py)
import narrate   # plain-language sentence per event (agent/narrate.py)

HERE = os.path.dirname(os.path.abspath(__file__))


EVENTS = {"file": None, "run_id": None, "agent": None}   # agent: for the plain-language "text"


EVENT_HOOKS = []


def open_event_log():
    """Append events to $RESULTS_DIR/<RUN_ID>/events.jsonl (one JSON object per line)."""
    run_id = os.environ.get("RUN_ID") or (
        "agent-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S"))
    results_dir = os.environ.get("RESULTS_DIR", os.path.join(HERE, "..", "results"))
    run_dir = os.path.join(results_dir, run_id)
    os.makedirs(run_dir, exist_ok=True)
    EVENTS["file"] = open(os.path.join(run_dir, "events.jsonl"), "a", encoding="utf-8")
    EVENTS["run_id"] = run_id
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
    print("[event] " + line)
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

    macon_app_placement{continuum_node,component}  1 where each component runs, 0 elsewhere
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
                            {"continuum_node": name, "component": comp})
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
    """Base class. Policy files in policies/ must define `CustomPolicy(Policy)`.

    `Policy` is injected into the policy module, so files need no import.
    `self.params` holds the "params" object from policy.conf.
    Node names are logical (edge-1, fog-1, cloud-1...).
    """
    params = {}

    def __init__(self, agent):
        self.agent = agent

    def should_migrate(self):
        raise NotImplementedError

    def select_component(self):
        """What to move. Default: the primary component (single-component apps)."""
        return self.agent.primary

    def select_target_node(self):
        """Where to move self.agent.target_component."""
        raise NotImplementedError

    def get_reason(self, target_node):
        return "Policy decision"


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
                spec = importlib.util.spec_from_file_location(f"macon_policy_{name}", path)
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

    # metrics.conf: {"name": {"query": "promql", "type": "scalar|per_node", "node_label": "..."}}
    def check_for_metrics_change(self):
        agent = self.agent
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
        names = list(metrics)
        async with httpx.AsyncClient(timeout=5.0) as http:
            responses = await asyncio.gather(
                *[http.get(f"{agent.prometheus_url}/api/v1/query",
                           params={"query": metrics[n]["query"]}) for n in names],
                return_exceptions=True,
            )
        for name, res in zip(names, responses):
            cfg = metrics[name]
            try:
                if isinstance(res, Exception):
                    raise res
                res.raise_for_status()
                results = res.json().get("data", {}).get("result", [])
            except Exception as e:
                print(f"[Monitor] ⚠️  Error en '{name}': {e!r}")
                agent.knowledge[name] = None
                continue
            if not results:
                agent.knowledge[name] = None
                continue
            if cfg.get("type", "scalar") == "per_node":
                # node_label: one label (key = its value) or a list (key = "v1->v2")
                labels = cfg.get("node_label", "continuum_node")
                labels = [labels] if isinstance(labels, str) else labels
                agent.knowledge[name] = {
                    "->".join(r["metric"][l] for l in labels): to_float(r["value"][1])
                    for r in results if all(r["metric"].get(l) for l in labels)
                }
            else:
                agent.knowledge[name] = to_float(results[0]["value"][1])

    async def run(self):
        agent = self.agent
        self.check_for_policy_change()
        self.check_for_metrics_change()

        loop = asyncio.get_running_loop()
        try:
            # make cluster-up regenerates the kubeconfig (new port and credentials).
            await loop.run_in_executor(None, agent.load_kube)
        except Exception as e:
            print(f"[Monitor] ❌ Kubeconfig not usable ({agent.kubeconfig_path}): {e!r}")
            return
        try:
            placement = await loop.run_in_executor(None, self.get_placement)
            if any(k and k not in agent.k8s_to_logical for k in placement.values()):
                await loop.run_in_executor(None, agent.refresh_inventory)
            agent.placement = {c: agent.k8s_to_logical.get(k, k) for c, k in placement.items() if k}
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
            component = agent.policy.select_component()                 # what
            agent.target_component = component
            if component in agent.components and agent.components[component].get("migrable", True):
                target = agent.policy.select_target_node()               # where
                if target == cnp.REMOTE:      # outside my site: Contract Net with PEERS
                    via = "contract-net"
                    target = (await agent.cnp.negotiate(self, agent.policy.cnp_request(component))
                              if agent.cnp else None)
            reason = agent.policy.get_reason(target) if target else None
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
    def wait_for_rollout(self, target_k8s_name, started, selector):
        """(ok, ready_s): ok when exactly one pod remains, Ready, on the target node.

        ready_s = seconds until a pod on the target was Ready (the app serves
        again); the old pod keeps draining its queue for a while after that.
        """
        agent = self.agent
        core = client.CoreV1Api()
        deadline = time.monotonic() + agent.rollout_timeout_s
        ready_s = None
        is_ready = lambda p: any(c.type == "Ready" and c.status == "True"
                                 for c in (p.status.conditions or []))
        while time.monotonic() < deadline:
            pods = core.list_namespaced_pod(
                namespace=agent.namespace, label_selector=selector
            ).items
            new = [p for p in pods if p.spec.node_name == target_k8s_name
                   and p.metadata.deletion_timestamp is None and is_ready(p)]
            if new and ready_s is None:
                ready_s = time.monotonic() - started
            if len(pods) == 1 and new:
                return True, ready_s
            time.sleep(1)
        return False, ready_s

    def migrate(self, target, component):
        agent = self.agent
        spec = agent.components[component]
        apps = client.AppsV1Api()
        dep = apps.read_namespaced_deployment(spec["deployment"], agent.namespace)
        # Remove any other pinning key, then pin by logical node name.
        # (A dict body is sent as a strategic merge patch; null deletes a key.)
        selector = {k: None for k in (dep.spec.template.spec.node_selector or {})}
        selector["continuum/name"] = target
        started = time.monotonic()
        apps.patch_namespaced_deployment(
            name=spec["deployment"],
            namespace=agent.namespace,
            body={"spec": {"template": {"spec": {"nodeSelector": selector}}}},
        )
        ok, ready_s = self.wait_for_rollout(agent.nodes[target]["k8s_name"], started, spec["selector"])
        return ok, ready_s, time.monotonic() - started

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
        if os.environ.get("XMPP_ALLOW_PLAIN", "1") == "1":
            self.client["feature_mechanisms"].config["unencrypted_plain"] = True
        await super()._async_connect()

    def load_components(self, path):
        """{name: {deployment, selector, migrable, tiers}} from app.conf, or the single app."""
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                conf = json.load(f)
            comps = conf["components"]
            for name, spec in comps.items():
                spec.setdefault("deployment", name)
                spec.setdefault("selector", f"app={spec['deployment']}")
                spec.setdefault("migrable", False)
            return comps
        return {"app": {"deployment": self.deployment, "selector": self.pod_label_selector,
                        "migrable": True}}

    def refresh_inventory(self):
        """Logical node inventory from the continuum/* node labels."""
        nodes = {}
        for n in client.CoreV1Api().list_node().items:
            labels = n.metadata.labels or {}
            name = labels.get("continuum/name")
            if not name:  # control plane
                continue
            nodes[name] = {
                "k8s_name": n.metadata.name,
                "tier": labels.get("continuum/tier"),
                "parent": labels.get("continuum/parent"),
                "profile": labels.get("continuum/profile"),
                "type": labels.get("continuum/type"),
            }
        self.nodes = nodes
        self.k8s_to_logical = {v["k8s_name"]: k for k, v in nodes.items()}

    def load_kube(self):
        """(Re)load the kubeconfig when the file changes. Returns True if reloaded.

        KUBE_SERVER overrides the API address: the generated kubeconfig points to
        https://0.0.0.0:<port>, which only works from the WSL host. Inside the
        macon_default network use https://k3d-continuum-serverlb:6443.
        """
        mtime = os.path.getmtime(self.kubeconfig_path)
        if mtime == self.kubeconfig_mtime:
            return False
        cfg = client.Configuration()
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

    async def setup(self):
        env = os.environ.get
        self.knowledge = {}
        self.migration_in_flight = False
        self.current_node = "unknown"
        self.nodes = {}
        self.k8s_to_logical = {}

        self.prometheus_url = env("PROMETHEUS_URL", "http://localhost:9090")
        self.namespace = env("APP_NAMESPACE", "apps")
        self.deployment = env("APP_DEPLOYMENT", "qos-app")
        self.pod_label_selector = env("APP_LABEL_SELECTOR", "app=qos-app")
        self.cooldown_s = float(env("COOLDOWN_S", "20"))
        self.rollout_timeout_s = float(env("ROLLOUT_TIMEOUT_S", "180"))
        self.kubeconfig_path = env(
            "KUBECONFIG",
            os.path.join(HERE, "..", "infra", ".generated", "kubeconfig-continuum.yaml"))
        self.kubeconfig_mtime = None

        # Hot-reloaded files. In the container the host's agent/ dir is mounted here.
        config_dir = env("AGENT_CONFIG_DIR", HERE)
        self.policies_dir = os.path.join(config_dir, "policies")
        self.policy_conf_path = os.path.join(config_dir, env("POLICY_CONF") or "policy.conf")
        self.metrics_conf_path = os.path.join(config_dir, env("METRICS_CONF") or "metrics.conf")
        # app.conf (optional): the application's components. Without it, one
        # component from APP_DEPLOYMENT / APP_LABEL_SELECTOR (qos-app).
        self.components = self.load_components(os.path.join(config_dir, env("APP_CONF") or "app.conf"))
        # No components (e.g. the cloud agent): monitor-only, Analyze/Plan/Execute do nothing.
        self.primary = next((c for c, s in self.components.items() if s.get("migrable", True)),
                            next(iter(self.components), None))
        # Node this agent answers for when it manages no app (AGENT_NODE, e.g. cloud-1).
        self.agent_node = env("AGENT_NODE", "")
        self.placement = {}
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
                  prometheus=self.prometheus_url, kubeconfig=self.kubeconfig_path,
                  config_dir=config_dir)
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
    env = os.environ.get
    run_dir = open_event_log()
    print(f"Events -> {run_dir}/events.jsonl")

    # docker stop sends SIGTERM; Ctrl+C sends SIGINT. Both stop the agent cleanly.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    jid = f"{env('AGENT_USER', 'cluster_agent')}@{env('XMPP_DOMAIN', 'localhost')}"
    agent = ClusterAgent(jid, env("AGENT_PASSWORD", "change-me"), verify_security=False)
    await agent.start(auto_register=True)
    print(f"Agent running as {jid}. Stop with Ctrl+C or docker stop.")
    while agent.is_alive() and not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except asyncio.TimeoutError:
            pass
    await agent.stop()
    agent.telemetry.shutdown()
    log_event("agent_stopped", node=agent.current_node,
              migration_in_flight=agent.migration_in_flight)
    EVENTS["file"].close()
    print("Agent stopped.")


if __name__ == "__main__":
    asyncio.run(main())
