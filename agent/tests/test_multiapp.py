"""One agent, several applications (apps.conf): the real ClusterAgent and its MAPE
behaviours, driven by hand on a fake cluster (no XMPP, no Kubernetes, no Prometheus).

Covers: every app monitored, at most one migration per cycle (plan_order, deferral,
no starvation), capacity accounting across the agent's apps, Contract Net offers not
double-booked, per-app params and priority, the single-app layout kept as before.
Run from agent/ with the agent's dependencies (e.g. in the agent image):
    python -m unittest tests.test_multiapp -v
"""
import asyncio
import contextlib
import datetime
import io
import json
import os
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AGENT_DIR)

try:
    import agent as agent_module
    import cnp
    HAVE = True
except ImportError:                 # spade not installed
    HAVE = False

NODES = {"edge-1": ("edge", "rpi", "fog-1"), "edge-2": ("edge", "rpi", "fog-1"),
         "fog-1": ("fog", "gateway", None), "cloud-1": ("cloud", "vm", None)}
RTT = {"edge-1->fog-1": 10.0, "edge-2->fog-1": 10.0, "edge-1->edge-2": 20.0,
       "fog-1->cloud-1": 40.0, "edge-1->cloud-1": 50.0, "edge-2->cloud-1": 50.0}


def app_conf(name, cpu_s=0.03):
    return {"name": name, "namespace": f"app-{name}", "components": {
        "gateway": {"deployment": "gateway", "selector": f"app.kubernetes.io/instance={name},c=gateway"},
        "logic": {"deployment": "logic", "selector": f"app.kubernetes.io/instance={name},c=logic",
                  "migrable": True, "tiers": ["edge", "fog", "cloud"], "cpu_s": cpu_s}}}


class World:
    """Where each pod runs and what Prometheus would answer."""

    def __init__(self):
        self.pods = {}                 # (namespace, selector) -> logical node
        self.node_cpu = {"edge-1": 1.0, "edge-2": 1.0, "fog-1": 0.3, "cloud-1": 0.1}
        self.apps = {}                 # app -> {qos, demand, own: {comp: cores}}

    def place(self, name, namespace, conf, where):
        for comp, spec in conf["components"].items():
            self.pods[(namespace, spec["selector"])] = where.get(comp, where.get("*"))
        self.apps.setdefault(name, {"qos": 1.0, "demand": 0.2, "own": {"logic": 0.2, "gateway": 0.05}})

    # kubernetes.client stand-in
    def CoreV1Api(self):
        world = self

        class Core:
            def list_node(self):
                return types.SimpleNamespace(items=[types.SimpleNamespace(metadata=types.SimpleNamespace(
                    name=f"k8s-{n}", labels={"continuum/name": n, "continuum/tier": t, "continuum/profile": p,
                                             **({"continuum/parent": par} if par else {})}))
                    for n, (t, p, par) in NODES.items()])

            def list_namespaced_pod(self, namespace, label_selector, field_selector=None):
                node = world.pods.get((namespace, label_selector))
                if not node:
                    return types.SimpleNamespace(items=[])
                pod = types.SimpleNamespace(
                    metadata=types.SimpleNamespace(deletion_timestamp=None,
                                                   creation_timestamp=datetime.datetime(2026, 1, 1)),
                    spec=types.SimpleNamespace(node_name=f"k8s-{node}"),
                    status=types.SimpleNamespace(conditions=[types.SimpleNamespace(type="Ready", status="True")]))
                return types.SimpleNamespace(items=[pod])
        return Core()


class FakeMetrics:
    def __init__(self, world):
        self.world = world
        self.queries = []

    async def query(self, metrics):
        self.queries.append(dict(metrics))
        out = {}
        for name, cfg in metrics.items():
            q = cfg["query"]
            m = re.search(r'app="([^"]+)"', q) or re.search(r'k8s_namespace_name="app-([^"]+)"', q)
            app = self.world.apps.get(m.group(1)) if m else None
            if name == "node_cpu_cores":
                out[name] = [{"metric": {"continuum_node": n}, "value": str(v)}
                             for n, v in self.world.node_cpu.items()]
            elif name == "link_rtt_ms":
                out[name] = [{"metric": {"continuum_node": k.split("->")[0], "peer_node": k.split("->")[1]},
                              "value": str(v)} for k, v in RTT.items()]
            elif app is None:
                out[name] = []
            elif name == "app_qos":
                out[name] = [{"metric": {}, "value": str(app["qos"])}]
            elif name in ("demand_cores", "demand_now_cores"):
                out[name] = [{"metric": {}, "value": str(app["demand"])}]
            elif name == "own_cpu_cores":
                out[name] = [{"metric": {"component": c}, "value": str(v)} for c, v in app["own"].items()]
            else:
                out[name] = []
        return out


class FakeActuator:
    def __init__(self, world):
        self.world, self.moves = world, []

    def move(self, namespace, spec, target, target_info, timeout_s):
        self.moves.append((namespace, spec["deployment"], target))
        self.world.pods[(namespace, spec["selector"])] = target
        return True, 1.0, 2.0


class Harness:
    """A ClusterAgent after setup(), with its behaviours run by hand."""

    def __init__(self, files, env=None, policy=None):
        self.dir = tempfile.TemporaryDirectory()
        d = self.dir.name
        for name, content in files.items():
            with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                f.write(content if isinstance(content, str) else json.dumps(content))
        if policy is not None:
            with open(os.path.join(d, "policy.conf"), "w", encoding="utf-8") as f:
                json.dump(policy, f)
        self.env = {"AGENT_CONFIG_DIR": d, "POLICIES_DIR": os.path.join(AGENT_DIR, "policies"),
                    "COOLDOWN_S": "0", "RESULTS_DIR": "", "KUBE_AUTH": "incluster",
                    "AGENT_USER": "agent_d1", **(env or {})}
        self.world = World()
        self.events = []
        self.added = []
        self.out = io.StringIO()

    def hook(self, kind, fields):
        self.events.append((kind, fields))

    def kinds(self, kind):
        return [f for k, f in self.events if k == kind]

    async def start(self):
        keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "PYTHONPATH")}
        self.patches = [mock.patch.dict(os.environ, {**keep, **self.env}, clear=True),
                        mock.patch.object(agent_module, "client", self.world)]
        for p in self.patches:
            p.start()
        agent_module.EVENT_HOOKS.append(self.hook)
        a = self.agent = agent_module.ClusterAgent(f"t{id(self)}@macon.local", "x")
        a.load_kube = lambda: (a.refresh_inventory() if not a.nodes else None) and False
        a.add_behaviour = lambda beh, template=None: (beh.set_agent(a), self.added.append(beh))
        with contextlib.redirect_stdout(self.out):
            await a.setup()
        a.metric_source = FakeMetrics(self.world)
        a.actuator = FakeActuator(self.world)
        self.added.clear()
        return a

    def stop(self):
        if self.hook in agent_module.EVENT_HOOKS:
            agent_module.EVENT_HOOKS.remove(self.hook)
        for p in reversed(getattr(self, "patches", [])):
            p.stop()
        self.dir.cleanup()

    async def run(self, beh):
        beh.set_agent(self.agent)
        with contextlib.redirect_stdout(self.out):
            await beh.run()

    async def cycle(self):
        """Monitor + Analyze, then the Plan / Execute they schedule. Returns the
        behaviours scheduled in this cycle (class names)."""
        self.added.clear()
        await self.run(agent_module.MonitorBehaviour(period=5))
        await self.run(agent_module.AnalyzeBehaviour(period=5))
        done = []
        while self.added:
            beh = self.added.pop(0)
            done.append(type(beh).__name__)
            await self.run(beh)
        return done


def two_apps(entries=None):
    a, b = app_conf("shop"), app_conf("blog")
    entries = entries or [{"app_conf": "app-shop.conf", "metrics_conf": "metrics-shop.conf",
                           "namespace": "app-shop"},
                          {"app_conf": "app-blog.conf", "metrics_conf": "metrics-blog.conf",
                           "namespace": "app-blog"}]
    return {"apps.conf": {"apps": entries}, "app-shop.conf": a, "app-blog.conf": b,
            "metrics-shop.conf": {}, "metrics-blog.conf": {}}, a, b


def arun(coro):
    return asyncio.run(coro)


@unittest.skipUnless(HAVE, "agent dependencies (spade) not installed")
class TwoApps(unittest.TestCase):
    OFFER = {"OFFER_NODES": "edge-1,edge-2,fog-1"}        # the domain; no peers

    def make(self, entries=None, policy=None, env=None, where=None):
        files, a, b = two_apps(entries)
        h = Harness(files, env={**self.OFFER, **(env or {})},
                    policy=policy or {"policy": "reactive", "params": {"min_dwell_s": 0}})
        self.addCleanup(h.stop)
        where = where or {"shop": {"*": "edge-1"}, "blog": {"*": "edge-2"}}
        h.world.place("shop", "app-shop", a, where["shop"])
        h.world.place("blog", "app-blog", b, where["blog"])
        return h

    def test_both_apps_monitored(self):
        h = self.make()
        h.world.apps["shop"]["qos"], h.world.apps["blog"]["qos"] = 0.95, 0.9

        async def go():
            a = await h.start()
            self.assertEqual([x.app_name for x in a.apps], ["shop", "blog"])
            self.assertEqual(await h.cycle(), [])
            return a
        a = arun(go())
        shop, blog = a.apps
        self.assertEqual((shop.knowledge["app_qos"], blog.knowledge["app_qos"]), (0.95, 0.9))
        self.assertEqual((shop.namespace, blog.namespace), ("app-shop", "app-blog"))
        self.assertEqual(shop.placement, {"gateway": "edge-1", "logic": "edge-1"})
        self.assertEqual(blog.placement, {"gateway": "edge-2", "logic": "edge-2"})
        self.assertEqual(a.placement["shop/logic"], "edge-1")         # merged view, <app>/<comp>
        self.assertEqual(a.knowledge["node_cpu_cores"]["fog-1"], 0.3)  # shared node metrics (CNP)
        # each app's queries are its own (placeholders filled per app)
        qs = h.agent.metric_source.queries
        self.assertTrue(any('app="shop"' in m["app_qos"]["query"] for m in qs))
        self.assertTrue(any('app="blog"' in m["app_qos"]["query"] for m in qs))
        # one policy object per app, events carry the app
        self.assertIsNot(shop.policy, blog.policy)
        self.assertIs(shop.policy.agent, shop)
        self.assertEqual(sorted(f["app"] for f in h.kinds("policy_changed")), ["blog", "shop"])
        obs = a.telemetry._placement(None)
        self.assertEqual({o.attributes["app"] for o in obs if o.value == 1}, {"shop", "blog"})

    def test_one_migration_per_cycle_worst_qos_first(self):
        h = self.make()
        h.world.apps["shop"].update(qos=0.5, demand=1.4, own={"logic": 1.0, "gateway": 0.0})
        h.world.apps["blog"].update(qos=0.4, demand=1.4, own={"logic": 1.0, "gateway": 0.0})

        async def go():
            await h.start()
            first = await h.cycle()
            h.world.apps["blog"]["qos"] = 0.95              # blog recovered on fog-1
            second = await h.cycle()
            return first, second
        first, second = arun(go())
        self.assertEqual(first, ["PlanBehaviour", "ExecuteBehaviour"])
        planned = h.kinds("migration_planned")
        self.assertEqual([(p["app"], p["component"], p["target"]) for p in planned][:1],
                         [("blog", "logic", "fog-1")])               # worst QoS first
        deferred = h.kinds("migration_deferred")
        self.assertEqual([(d["app"], d["by"]) for d in deferred][:1], [("shop", "blog")])
        import narrate
        self.assertEqual(narrate.describe("migration_deferred", deferred[0], "Agent d1", {}),
                         "Agent d1 postpones moving shop's logic: blog moves first (one move at a time)")
        self.assertEqual(h.agent.actuator.moves[:1], [("app-blog", "logic", "fog-1")])
        self.assertEqual(h.kinds("migration_done")[0]["app"], "blog")
        # Next cycle: fog-1 still measures 0.3 cores (lag), but blog's logic (1.4 cores)
        # is there now: shop must not be planned onto the same cores.
        self.assertEqual(len(h.agent.actuator.moves), 1)
        self.assertNotIn("ExecuteBehaviour", second)
        skipped = h.kinds("migration_skipped")
        self.assertEqual([(s["app"], s["target"]) for s in skipped], [("shop", None)])
        self.assertFalse(h.agent.migration_in_flight)

    def test_without_sibling_accounting_both_would_pick_the_fog(self):
        """Control for the test above: shop alone sees fog-1 free and goes there."""
        h = self.make()
        h.world.apps["shop"].update(qos=0.5, demand=1.4, own={"logic": 1.0, "gateway": 0.0})

        async def go():
            await h.start()
            await h.cycle()
        arun(go())
        self.assertEqual(h.agent.actuator.moves, [("app-shop", "logic", "fog-1")])

    def test_priority_beats_worse_qos(self):
        files_entries = [{"app_conf": "app-shop.conf", "metrics_conf": "metrics-shop.conf", "priority": 1},
                         {"app_conf": "app-blog.conf", "metrics_conf": "metrics-blog.conf"}]
        h = self.make(entries=files_entries)
        h.world.apps["shop"].update(qos=0.6, demand=1.4, own={"logic": 1.0, "gateway": 0.0})
        h.world.apps["blog"].update(qos=0.2, demand=1.4, own={"logic": 1.0, "gateway": 0.0})

        async def go():
            a = await h.start()
            self.assertEqual([x.namespace for x in a.apps], ["app-shop", "app-blog"])  # from app.conf
            await h.cycle()
        arun(go())
        self.assertEqual(h.agent.actuator.moves, [("app-shop", "logic", "fog-1")])

    def test_next_app_planned_when_the_first_has_no_move(self):
        """blog (worst QoS) has nowhere to go (its tiers allow only the cloud, outside
        the domain): shop is planned in the same cycle instead of starving."""
        h = self.make()
        h.world.apps["shop"].update(qos=0.5, demand=1.4, own={"logic": 1.0, "gateway": 0.0})
        h.world.apps["blog"].update(qos=0.2, demand=1.4, own={"logic": 1.0, "gateway": 0.0})

        async def go():
            a = await h.start()
            a.apps[1].components["logic"]["tiers"] = ["cloud"]
            await h.cycle()
        arun(go())
        self.assertEqual([s["app"] for s in h.kinds("migration_skipped")], ["blog"])
        self.assertEqual(h.agent.actuator.moves, [("app-shop", "logic", "fog-1")])
        self.assertEqual(h.kinds("migration_deferred"), [])

    def test_per_app_params(self):
        entries = [{"app_conf": "app-shop.conf", "metrics_conf": "metrics-shop.conf"},
                   {"app_conf": "app-blog.conf", "metrics_conf": "metrics-blog.conf",
                    "params": {"qos_min": 0.5}}]
        h = self.make(entries=entries, policy={"policy": "reactive", "params": {"qos_min": 0.8, "min_dwell_s": 0}})
        h.world.apps["shop"].update(qos=0.95)
        h.world.apps["blog"].update(qos=0.6, demand=1.4, own={"logic": 1.0, "gateway": 0.0})

        async def go():
            a = await h.start()
            await h.cycle()
            return a
        a = arun(go())
        shop, blog = a.apps
        self.assertEqual(shop.policy.param("qos_min"), 0.8)
        self.assertEqual(blog.policy.param("qos_min"), 0.5)
        self.assertEqual(blog.policy.param("min_dwell_s"), 0)          # the rest from policy.conf
        self.assertEqual(h.agent.actuator.moves, [])                    # 0.6 >= blog's 0.5

    def test_cnp_offers_count_all_my_apps(self):
        """A peer asks for 1 core while shop's logic (1.4 cores) has just arrived on
        fog-1 and the measured CPU (0.3) does not show it yet: no offer of fog-1."""
        h = self.make(where={"shop": {"gateway": "edge-1", "logic": "fog-1"}, "blog": {"*": "edge-2"}})
        h.world.apps["shop"].update(qos=0.95, demand=1.4, own={"logic": 0.2, "gateway": 0.0})
        h.world.apps["blog"].update(qos=0.95)
        sent = []

        async def go():
            a = await h.start()
            await h.cycle()

            async def send(beh, to, performative, conv, body, role):
                sent.append((performative, body))
            a.cnp.send = send
            part = cnp.ParticipantBehaviour(a.cnp)
            req = {"component": "x", "demand_cores": 1.0, "tiers": ["fog"], "origin": "fog-9",
                   "peer_nodes": [], "deadline": None}
            await part.on_cfp("c1", "peer@macon.local", req, 0.0)
            self.assertAlmostEqual(a.cnp.committed("fog-1"), 1.4 + 0.0)
            return a
        a = arun(go())
        self.assertEqual(sent[0][0], "refuse")
        self.assertEqual(sent[0][1]["reason"], "no_capacity")
        self.assertEqual(a.cnp.reservations.items, {})

    def test_peer_reservation_counts_for_my_apps(self):
        """A reservation proposed to a peer on fog-1 is not free for my apps either."""
        h = self.make()
        h.world.apps["shop"].update(qos=0.5, demand=1.4, own={"logic": 1.0, "gateway": 0.0})

        async def go():
            a = await h.start()
            a.cnp.reservations.add("c1", "fog-1", 1.0, "peer@x", "x", ttl_s=60, now=0)
            a.cnp.reservations.items["c1"]["expires"] = float("inf")
            await h.cycle()
        arun(go())
        self.assertEqual(h.agent.actuator.moves, [])

    def test_can_offer_needs_every_app(self):
        h = self.make(where={"shop": {"gateway": "edge-1", "logic": "fog-1"}, "blog": {"*": "edge-2"}},
                      policy={"policy": "passive"})            # monitors app_qos, never moves
        h.world.apps["shop"].update(qos=0.95)
        h.world.apps["blog"].update(qos=0.5)

        async def go():
            a = await h.start()
            await h.cycle()
            return a
        a = arun(go())
        self.assertFalse(a.can_offer("edge-2"))     # blog runs there with a low QoS
        self.assertTrue(a.can_offer("fog-1"))       # shop is fine there
        a.apps[1].policy.can_offer = lambda node: node != "fog-1"
        self.assertFalse(a.can_offer("fog-1"))      # a policy's own can_offer is honoured
        a.migration_in_flight = True
        self.assertFalse(a.can_offer("edge-1"))

    def test_cnp_keys_are_per_app(self):
        h = self.make()

        async def go():
            a = await h.start()
            await h.cycle()
            return a
        a = arun(go())
        shop = a.apps[0]
        self.assertEqual(shop.cnp_key("logic"), "shop/logic")
        self.assertEqual(shop.cnp_request("logic")["component"], "shop/logic")
        self.assertEqual(shop.cnp_request("logic")["namespace"], "app-shop")

    def test_duplicate_app_names_rejected(self):
        files, a, _ = two_apps([{"app_conf": "app-shop.conf"}, {"app_conf": "app-shop.conf"}])
        h = Harness(files, policy={"policy": ""})
        self.addCleanup(h.stop)
        with self.assertRaises(ValueError):
            arun(h.start())


@unittest.skipUnless(HAVE, "agent dependencies (spade) not installed")
class OneApp(unittest.TestCase):
    """Without apps.conf: app.conf + metrics.conf + APP_NAMESPACE, as in v0.7."""

    def test_single_layout(self):
        conf = app_conf("chain")
        h = Harness({"app.conf": conf, "metrics.conf": {}},
                    env={"APP_NAMESPACE": "app-chain", "OFFER_NODES": "edge-1,edge-2,fog-1"},
                    policy={"policy": "reactive", "params": {"min_dwell_s": 0}})
        self.addCleanup(h.stop)
        h.world.place("chain", "app-chain", conf, {"*": "edge-1"})
        h.world.apps["chain"].update(qos=0.5, demand=1.4, own={"logic": 1.0, "gateway": 0.0})

        async def go():
            a = await h.start()
            await h.cycle()
            return a
        a = arun(go())
        self.assertEqual(len(a.apps), 1)
        app = a.apps[0]
        self.assertEqual((app.app_name, app.namespace), ("chain", "app-chain"))
        self.assertIs(a.placement, app.placement)
        self.assertIs(a.knowledge, app.knowledge)
        self.assertIs(a.policy, app.policy)
        self.assertEqual(a.current_node, "fog-1")
        self.assertEqual(app.cnp_key("logic"), "logic")                 # CFPs as in v0.7
        self.assertEqual(app.cnp_request("logic")["component"], "logic")
        self.assertEqual(a.committed_cores("fog-1"), 0.0)               # v0.7 offer accounting
        self.assertEqual(h.agent.actuator.moves, [("app-chain", "logic", "fog-1")])
        self.assertEqual(h.kinds("migration_deferred"), [])
        started = h.kinds("agent_started")[0]
        self.assertEqual((started["primary"], started["namespace"]), ("logic", "app-chain"))
        self.assertEqual(sorted(started["components"]), ["gateway", "logic"])
        self.assertIn("[Monitor] node=", h.out.getvalue())

    def test_no_app_conf_is_the_qos_app(self):
        h = Harness({}, env={"APP_NAMESPACE": "apps"}, policy={"policy": ""})
        self.addCleanup(h.stop)
        a = arun(h.start())
        self.assertEqual(a.apps[0].app_name, "qos-app")
        self.assertEqual(a.components, {"app": {"deployment": "qos-app", "selector": "app=qos-app",
                                                "migrable": True}})


if __name__ == "__main__":
    unittest.main()
