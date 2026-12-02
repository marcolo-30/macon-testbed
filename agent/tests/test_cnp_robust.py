"""Contract Net robustness tests: lease, release on stop, CFP backoff, templates.

No XMPP, no Kubernetes: agents are stubs on an in-memory bus that dispatches
each message like SPADE does (to every behaviour whose template matches).
Run from agent/ with the agent's dependencies (e.g. in the agent image):
    python -m unittest discover -s tests -v
"""
import asyncio
import os
import sys
import time
import types
import unittest

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AGENT_DIR)

import cnp  # noqa: E402
from spade.message import Message  # noqa: E402
from test_cnp import NODES, RTT, load_policy  # noqa: E402

NODES = {**NODES, "edge-1": {"tier": "edge", "profile": "rpi"}}
for _n, _info in NODES.items():
    _info.setdefault("k8s_name", f"k8s-{_n}")


class Bus:
    """In-memory XMPP: queue of sent messages, delivered by pump()."""

    def __init__(self):
        self.agents, self.queue, self.log = {}, [], []

    def agent(self, name, offer, peers, knowledge=None, **kw):
        a = StubAgent(self, name, offer, [jid(p) for p in peers], knowledge, **kw)
        self.agents[a.jid] = a
        return a

    async def pump(self):
        while self.queue:
            msg = self.queue.pop(0)
            target = self.agents.get(str(msg.to))
            if target is None:            # stopped agent: message lost
                continue
            for beh, tpl in list(target.behaviours):
                if tpl is None or tpl.match(msg):
                    await feed(beh, msg)

    async def run(self, coro):
        """Run an initiator coroutine (e.g. negotiate) while delivering messages."""
        task = asyncio.ensure_future(coro)
        while not task.done():
            await self.pump()
            await asyncio.sleep(0.01)
        await self.pump()
        return task.result()

    def sent(self, performative=None, **body):
        return [(str(m.sender), str(m.to), m.get_metadata("performative"), m.body)
                for m in self.log
                if (performative is None or m.get_metadata("performative") == performative)
                and all(f'"{k}": "{v}"' in m.body for k, v in body.items())]


def jid(name):
    return f"{name}@macon.local"


async def feed(beh, msg):
    async def receive(timeout=None):
        return msg
    beh.receive = receive
    await beh.run()


class StubAgent:
    def __init__(self, bus, name, offer, peers, knowledge, **cnp_kw):
        self.bus, self.jid, self.name = bus, jid(name), name
        self.nodes = NODES
        self.knowledge = knowledge if knowledge is not None else {
            "node_cpu_cores": {"fog-1": 1.9, "fog-2": 1.9, "cloud-1": 0.3, "edge-1": 0.1},
            "link_rtt_ms": RTT}
        self.placement, self.migration_in_flight = {}, False
        self.policy = types.SimpleNamespace(can_offer=lambda node: True)
        self.behaviours, self.events, self.stopped = [], [], False
        self.cnp = cnp.ContractNet(self, lambda kind, **f: self.events.append((kind, f)),
                                   peers=peers, offer_nodes=offer, **cnp_kw)
        self.cnp.start()

    def add_behaviour(self, beh, template=None):
        async def send(msg, me=self):
            msg.sender = me.jid
            me.bus.queue.append(msg)
            me.bus.log.append(msg)
        beh.send = send
        self.behaviours.append((beh, template))

    async def stop(self):              # wrapped by ContractNet.start (shutdown first)
        self.stopped = True
        self.bus.agents.pop(self.jid, None)

    def kinds(self, kind, **match):
        return [f for k, f in self.events
                if k == kind and all(f.get(x) == v for x, v in match.items())]


def request(demand=1.0, origin="fog-1", tiers=("fog", "cloud")):
    return {"component": "analysis", "demand_cores": demand, "state_mib": 10,
            "tiers": list(tiers), "origin": origin, "peer_nodes": [origin],
            "namespace": "hosp-a", "selector": "app=onco-analysis", "min_score": None}


async def migrate(bus, a, origin, target):
    """Award + successful migration: the contract becomes active, the host occupied."""
    node = await bus.run(a.cnp.negotiate(a.cnp.participant, request(1.0, origin)))
    assert node == target, node
    await bus.run(a.cnp.after_migration(a.cnp.participant, "analysis", origin, target, True))
    a.placement["analysis"] = target


class PureLogic(unittest.TestCase):

    def test_backoff_sequence(self):
        self.assertEqual([cnp.backoff_s(k, 30, 2, 300) for k in range(7)],
                         [30, 30, 60, 120, 240, 300, 300])

    def test_lease_lifecycle(self):
        r = cnp.Reservations()
        r.add("c1", "cloud-1", 1.0, "a", "analysis", ttl_s=20, now=0)
        r.accept("c1", 240, now=1)
        self.assertTrue(r.occupy("c1", lease_s=45, now=10))
        self.assertEqual(r.expire(now=50), [])
        self.assertIsNone(r.renew("c1", "intruder", 45, now=50))     # only the holder renews
        self.assertTrue(r.renew("c1", "a", 45, now=50))
        self.assertEqual(r.expire(now=90), [])                       # 50 + 45 = 95
        gone = r.expire(now=96)
        self.assertEqual([(c, i["state"]) for c, i in gone], [("c1", "occupied")])
        r.adopt("c2", "cloud-1", 1.0, "a", "analysis", 45, now=0, namespace="n", selector="s")
        self.assertEqual((r.items["c2"]["state"], r.items["c2"]["expires"]), ("occupied", 45))

    def test_useful_peers(self):
        a = types.SimpleNamespace(jid="a@x", name="a", nodes=NODES)
        c = cnp.ContractNet(a, lambda *x, **y: None, peers=["b@x", "cloud@x"], offer_nodes=["fog-1"])
        self.assertEqual(c.useful_peers("fog-2"), ["b@x", "cloud@x"])     # unknown: ask
        c.learn("b@x", {"offer_nodes": ["fog-2"]})
        c.learn("cloud@x", {"offer_nodes": ["cloud-1"]})
        self.assertEqual(c.useful_peers("fog-2"), ["cloud@x"])            # b offers only origin
        self.assertEqual(c.useful_peers("fog-2", ["edge", "fog"]), [])    # cloud tier not allowed
        self.assertEqual(c.useful_peers("fog-1"), ["b@x", "cloud@x"])


class Templates(unittest.TestCase):
    """Contract Net and MAPE behaviours never take each other's messages."""

    def msg(self, role, performative, protocol=cnp.PROTOCOL):
        return Message(to="x@macon.local", body="{}", metadata={
            "protocol": protocol, "performative": performative, "cnp_role": role})

    def test_roles_are_disjoint(self):
        to_part = cnp.template("initiator", cnp.TO_PARTICIPANT)
        to_init = cnp.template("participant", cnp.TO_INITIATOR)
        for p in cnp.TO_PARTICIPANT:
            self.assertTrue(to_part.match(self.msg("initiator", p)))
            self.assertFalse(to_init.match(self.msg("initiator", p)))
        for p in cnp.TO_INITIATOR:
            self.assertTrue(to_init.match(self.msg("participant", p)))
            self.assertFalse(to_part.match(self.msg("participant", p)))
        plain = Message(to="x@macon.local", body="hello")
        other = self.msg("initiator", "cfp", protocol="something-else")
        for t in (to_part, to_init):
            self.assertFalse(t.match(plain))
            self.assertFalse(t.match(other))

    def test_mape_behaviours_receive_nothing(self):
        import agent as agent_module
        behaviours = [agent_module.MonitorBehaviour(period=5), agent_module.AnalyzeBehaviour(period=5),
                      agent_module.PlanBehaviour(), agent_module.ExecuteBehaviour()]
        for b in behaviours:
            self.assertIsNone(b.template)
            for p in cnp.TO_PARTICIPANT:
                self.assertFalse(b.match(self.msg("initiator", p)), (b, p))
            for p in cnp.TO_INITIATOR:
                self.assertFalse(b.match(self.msg("participant", p)), (b, p))
            self.assertFalse(b.match(Message(to="x@macon.local", body="hello")))

    def test_bus_dispatch_reaches_only_cnp_role(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud"])
        delivered = []
        for beh, tpl in a.behaviours:
            if tpl is None or tpl.match(self.msg("participant", "refuse")):
                delivered.append(type(beh).__name__)
        self.assertEqual(delivered, ["InitiatorBehaviour"])


class Lease(unittest.TestCase):

    def test_renewal_keeps_and_missing_renewals_free(self):
        asyncio.run(self._renewal())

    async def _renewal(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud", "b"])
        b = bus.agent("b", ["fog-2"], ["a", "cloud"])
        c = bus.agent("cloud", ["cloud-1"], [])
        c.cnp.pod_check = False
        await migrate(bus, a, "fog-1", "cloud-1")
        conv, r = next(iter(c.cnp.reservations.items.items()))
        self.assertEqual((r["state"], r["namespace"], r["selector"]),
                         ("occupied", "hosp-a", "app=onco-analysis"))
        self.assertAlmostEqual(r["expires"] - time.time(), 45, delta=2)   # 15 s x 3 misses
        # Holder renews: the lease moves forward.
        r["expires"] = time.time() + 1
        await a.cnp.renew_leases(a.cnp.participant)
        await bus.pump()
        self.assertGreater(r["expires"], time.time() + 40)
        # b asks for more than is left: refused; the cloud now knows b as an initiator.
        self.assertIsNone(await bus.run(b.cnp.negotiate(b.cnp.participant, request(3.5, "fog-2"))))
        self.assertEqual(b.cnp.freed_at, float("-inf"))
        # Holder silent (e.g. killed): after the lease, the host frees it and tells peers.
        await c.cnp.expire(c.cnp.participant, time.time() + 60)
        await bus.pump()
        self.assertEqual(c.kinds("cnp_release", conv=conv)[-1]["reason"], "lease_expired")
        self.assertEqual(c.cnp.reservations.items, {})
        freed = bus.sent("inform", event="capacity_freed")
        self.assertEqual({to for _, to, _, _ in freed}, {b.jid})      # not to the holder itself
        self.assertGreater(b.cnp.freed_at, float("-inf"))
        self.assertEqual(b.cnp.peer_offers[c.jid], ["cloud-1"])

    def test_restarted_host_adopts_on_renewal(self):
        asyncio.run(self._adopt())

    async def _adopt(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud"])
        c = bus.agent("cloud", ["cloud-1"], [])
        c.cnp.pod_check = False
        await migrate(bus, a, "fog-1", "cloud-1")
        conv = next(iter(a.cnp.contracts))
        c2 = bus.agent("cloud", ["cloud-1"], [])                     # same JID, empty memory
        await a.cnp.renew_leases(a.cnp.participant)
        await bus.pump()
        r = c2.cnp.reservations.items[conv]
        self.assertEqual((r["state"], r["node"], r["holder"], r["cores"]),
                         ("occupied", "cloud-1", a.jid, 1.0))
        self.assertTrue(c2.kinds("cnp_occupied", conv=conv)[0]["adopted"])

    def test_renewal_to_a_host_that_does_not_offer_the_node(self):
        asyncio.run(self._unknown())

    async def _unknown(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud"])
        c = bus.agent("cloud", ["cloud-1"], [])
        await migrate(bus, a, "fog-1", "cloud-1")
        conv = next(iter(a.cnp.contracts))
        bus.agent("cloud", ["edge-1"], [])                            # reconfigured host
        await a.cnp.renew_leases(a.cnp.participant)
        await bus.pump()
        self.assertEqual(a.cnp.contracts, {})
        self.assertEqual(a.kinds("cnp_contract_broken", conv=conv)[0]["reason"], "unknown_contract")
        self.assertIsNotNone(c)

    def test_lease_disabled(self):
        asyncio.run(self._disabled())

    async def _disabled(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud"], lease_s=0)
        c = bus.agent("cloud", ["cloud-1"], [], lease_s=0)
        await migrate(bus, a, "fog-1", "cloud-1")
        r = next(iter(c.cnp.reservations.items.values()))
        self.assertEqual((r["state"], r["expires"]), ("occupied", None))
        self.assertEqual(await c.cnp.expire(c.cnp.participant, time.time() + 10_000), None)
        self.assertEqual(len(c.cnp.reservations.items), 1)

    def test_host_pod_check(self):
        asyncio.run(self._pods())

    async def _pods(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud"])
        c = bus.agent("cloud", ["cloud-1"], [])
        await migrate(bus, a, "fog-1", "cloud-1")
        conv = next(iter(c.cnp.reservations.items))
        calls = []

        def pods(n):
            def pods_on(namespace, selector, k8s_node):
                calls.append((namespace, selector, k8s_node))
                return n
            return pods_on
        c.cnp.pods_on = pods(None)                       # no access: keep it
        for _ in range(3):
            await c.cnp.check_pods(c.cnp.participant)
        self.assertIn(conv, c.cnp.reservations.items)
        self.assertEqual(calls[0], ("hosp-a", "app=onco-analysis", "k8s-cloud-1"))
        c.cnp.pods_on = pods(0)                          # one miss, then the pod is back
        await c.cnp.check_pods(c.cnp.participant)
        c.cnp.pods_on = pods(1)
        await c.cnp.check_pods(c.cnp.participant)
        c.cnp.pods_on = pods(0)
        await c.cnp.check_pods(c.cnp.participant)
        self.assertIn(conv, c.cnp.reservations.items)
        await c.cnp.check_pods(c.cnp.participant)       # 2 consecutive misses
        await bus.pump()
        self.assertNotIn(conv, c.cnp.reservations.items)
        self.assertEqual(c.kinds("cnp_release", conv=conv)[0]["reason"], "component_gone")
        self.assertEqual(a.cnp.contracts, {})            # FAILURE component_gone to the holder
        self.assertEqual(a.kinds("cnp_contract_broken", conv=conv)[0]["reason"], "component_gone")

    def test_pods_on_without_kubernetes_access(self):
        a = types.SimpleNamespace(jid="a@x", name="a", nodes=NODES)
        events = []
        c = cnp.ContractNet(a, lambda kind, **f: events.append((kind, f)), offer_nodes=["fog-1"])
        # No kubeconfig loaded in the test: the call fails -> unknown, logged once.
        self.assertIsNone(c.pods_on("hosp-a", "app=x", "k8s-fog-1"))
        self.assertIsNone(c.pods_on("hosp-a", "app=x", "k8s-fog-1"))
        self.assertEqual([k for k, _ in events], ["cnp_pod_check_unavailable"])

    def test_holder_releases_when_component_moved(self):
        asyncio.run(self._moved())

    async def _moved(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud"])
        c = bus.agent("cloud", ["cloud-1"], [])
        c.cnp.pod_check = False
        await migrate(bus, a, "fog-1", "cloud-1")
        a.placement["analysis"] = "fog-1"                # moved without the agent (e.g. by hand)
        a.migration_in_flight = True                     # during a migration: no decision
        await a.cnp.renew_leases(a.cnp.participant)
        a.migration_in_flight = False
        await a.cnp.renew_leases(a.cnp.participant)      # first sighting: renew anyway
        self.assertEqual(len(a.cnp.contracts), 1)
        await a.cnp.renew_leases(a.cnp.participant)      # second: release
        await bus.pump()
        self.assertEqual(a.cnp.contracts, {})
        self.assertEqual(c.kinds("cnp_release")[-1]["reason"], "component_moved")
        self.assertEqual(c.cnp.reservations.items, {})


class Stop(unittest.TestCase):

    def test_holder_stop_releases(self):
        asyncio.run(self._holder())

    async def _holder(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud"])
        c = bus.agent("cloud", ["cloud-1"], [])
        await migrate(bus, a, "fog-1", "cloud-1")
        await a.stop()
        self.assertTrue(a.stopped)
        await bus.pump()
        self.assertEqual(c.cnp.reservations.items, {})
        self.assertEqual(c.kinds("cnp_release")[-1]["reason"], "holder_stopped")
        self.assertEqual(len(a.kinds("cnp_shutdown")[0]["released"]), 1)
        await a.stop()                                   # idempotent
        self.assertEqual(len(a.kinds("cnp_shutdown")), 1)

    def test_host_stop_fails_pending_keeps_occupied(self):
        asyncio.run(self._host())

    async def _host(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud"])
        b = bus.agent("b", ["fog-2"], ["cloud"])
        c = bus.agent("cloud", ["cloud-1"], [])
        await migrate(bus, a, "fog-1", "cloud-1")        # occupied by a
        node = await bus.run(b.cnp.negotiate(b.cnp.participant, request(1.0, "fog-2")))
        self.assertEqual(node, "cloud-1")                # accepted for b, migration running
        await c.stop()
        await bus.pump()
        shutdown = c.kinds("cnp_shutdown")[0]
        self.assertEqual((len(shutdown["failed"]), [k["holder"] for k in shutdown["kept_occupied"]]),
                         (1, [a.jid]))
        self.assertEqual(b.cnp.contracts, {})            # FAILURE host_stopped -> contract broken
        self.assertEqual(b.kinds("cnp_contract_broken")[0]["reason"], "host_stopped")
        self.assertEqual(len(a.cnp.contracts), 1)        # a keeps renewing its occupied node

    def test_stop_during_negotiation(self):
        asyncio.run(self._negotiating())

    async def _negotiating(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud"])
        c = bus.agent("cloud", ["cloud-1"], [])
        task = asyncio.ensure_future(a.cnp.negotiate(a.cnp.participant, request(1.0, "fog-1")))
        await asyncio.sleep(0)                           # CFP sent
        await bus.pump()                                 # cloud proposes and reserves
        self.assertEqual([r["state"] for r in c.cnp.reservations.items.values()], ["proposed"])
        await a.stop()
        self.assertIsNone(await task)
        await bus.pump()
        self.assertEqual(c.cnp.reservations.items, {})
        self.assertEqual(c.kinds("cnp_release")[-1]["reason"], "rejected")
        self.assertTrue(bus.sent("reject-proposal", reason="initiator_stopped"))
        self.assertEqual(a.kinds("cnp_no_award")[-1]["reason"], "stopping")
        self.assertEqual(bus.sent("accept-proposal"), [])

    def test_stopping_host_refuses_cfps(self):
        asyncio.run(self._refuse())

    async def _refuse(self):
        bus = Bus()
        a = bus.agent("a", ["fog-1"], ["cloud"])
        c = bus.agent("cloud", ["cloud-1"], [])
        c.cnp.stopping = True
        self.assertIsNone(await bus.run(a.cnp.negotiate(a.cnp.participant, request())))
        self.assertTrue(bus.sent("refuse", reason="host_stopping"))


class NoUselessCfps(unittest.TestCase):

    def test_peer_offering_only_origin_is_skipped(self):
        """mas-dash5: analysis of A runs on fog-2 (B's node); B can only offer fog-2."""
        asyncio.run(self._dash5())

    async def _dash5(self):
        bus = Bus()
        knowledge = {"node_cpu_cores": {"fog-1": 1.9, "fog-2": 1.9, "cloud-1": 3.5},
                     "link_rtt_ms": RTT}
        a = bus.agent("a", ["fog-1"], ["b", "cloud"], knowledge)
        bus.agent("b", ["fog-2"], ["a", "cloud"], knowledge)
        bus.agent("cloud", ["cloud-1"], [], knowledge)
        self.assertIsNone(await bus.run(a.cnp.negotiate(a.cnp.participant, request(1.0, "fog-2"))))
        self.assertEqual(len(bus.sent("cfp")), 2)
        self.assertEqual(a.cnp.streak["analysis"], 1)
        self.assertEqual(a.cnp.useful_peers("fog-2", ["fog", "cloud"]), [jid("cloud")])
        self.assertIsNone(await bus.run(a.cnp.negotiate(a.cnp.participant, request(1.0, "fog-2"))))
        self.assertEqual([to for _, to, _, _ in bus.sent("cfp")][2:], [jid("cloud")])
        self.assertEqual(a.cnp.streak["analysis"], 2)
        a.cnp.peer_offers[jid("cloud")] = ["fog-2"]      # nobody left to ask: no CFP at all
        self.assertIsNone(await bus.run(a.cnp.negotiate(a.cnp.participant, request(1.0, "fog-2"))))
        self.assertEqual(len(bus.sent("cfp")), 3)
        self.assertEqual(a.kinds("cnp_cfp_skipped")[0]["reason"], "no_useful_peers")


class QosCnpBackoff(unittest.TestCase):

    def policy(self):
        agent = types.SimpleNamespace(
            jid="site_a@macon.local", name="site_a", nodes=NODES, migration_in_flight=False,
            namespace="hosp-a",
            knowledge={"node_cpu_cores": {"fog-1": 1.8, "fog-2": 1.9, "cloud-1": 3.8},
                       "link_rtt_ms": RTT, "app_qos": 0.5},
            components={"analysis": {"migrable": True, "tiers": ["fog", "cloud"],
                                     "peers": ["broker"], "selector": "app=onco-analysis"},
                        "broker": {}},
            placement={"analysis": "fog-1", "broker": "fog-1"})
        agent.cnp = cnp.ContractNet(agent, lambda *a, **k: None,
                                    peers=["b@macon.local", "cloud@macon.local"],
                                    offer_nodes=["fog-1"])
        return load_policy("legacy/qos_cnp", agent)

    def test_exponential_backoff_and_resets(self):
        p = self.policy()
        c = p.agent.cnp
        target, _ = p.pick_node("analysis", 1.5)
        self.assertEqual(target, cnp.REMOTE)
        req = p.cnp_request("analysis")
        self.assertEqual((req["namespace"], req["selector"]), ("hosp-a", "app=onco-analysis"))
        sent = p.last_cfp
        for streak, wait in ((1, 30), (2, 60), (3, 120), (4, 240), (5, 300), (9, 300)):
            c.streak["analysis"] = streak
            p.last_cfp = time.monotonic()
            self.assertAlmostEqual(p.cfp_wait("analysis"), wait, delta=1)
            target, scores = p.pick_node("analysis", 1.5)
            self.assertIsNone(target)
            self.assertIn("CFP backoff", scores[cnp.REMOTE])
        # Waited long enough: the next CFP goes out.
        p.last_cfp = time.monotonic() - 301
        self.assertEqual(p.pick_node("analysis", 1.5)[0], cnp.REMOTE)
        # A peer announced freed capacity after my last CFP: ask now.
        c.streak["analysis"] = 4
        p.last_cfp = time.monotonic()
        c.freed_at = time.monotonic() + 0.001
        self.assertLessEqual(p.cfp_wait("analysis"), 0)
        self.assertEqual(c.streak["analysis"], 0)
        # QoS back at qos_min: streak cleared.
        c.streak["analysis"] = 4
        p.agent.knowledge["app_qos"] = 0.9
        p.should_migrate()
        self.assertEqual(c.streak, {})
        self.assertGreater(p.last_cfp, sent)

    def test_custom_backoff_params(self):
        p = self.policy()
        p.params = {"cfp_backoff_s": 10, "cfp_backoff_factor": 3, "cfp_backoff_max_s": 50}
        p.last_cfp = time.monotonic()
        waits = []
        for streak in range(1, 5):
            p.agent.cnp.streak["analysis"] = streak
            waits.append(round(p.cfp_wait("analysis")))
        self.assertEqual(waits, [10, 30, 50, 50])

    def test_no_cfp_when_peers_offer_only_origin(self):
        p = self.policy()
        p.agent.placement["analysis"] = "fog-2"
        p.agent.cnp.learn("b@macon.local", {"offer_nodes": ["fog-2"]})
        p.agent.cnp.learn("cloud@macon.local", {"offer_nodes": ["fog-2"]})
        target, scores = p.pick_node("analysis", 1.5)
        self.assertIsNone(target)
        self.assertEqual(scores[cnp.REMOTE], "no peer offers a node other than fog-2")


class Narrate(unittest.TestCase):

    def test_new_events(self):
        import narrate
        me, nodes = "Cloud", NODES
        msg = lambda p, **b: {"dir": "out", "performative": p, "peer": "agent_a@macon.local",
                              "body": {"component": "analysis", "node": "cloud-1", **b}}
        renew = msg("inform", result="renew")
        self.assertIsNone(narrate.describe("cnp_msg", renew, me, nodes))
        self.assertEqual(narrate.columns("cnp_msg", renew, me, nodes), {})     # hidden in Grafana
        freed = msg("inform", event="capacity_freed", cores=1.0)
        self.assertIn("has room again", narrate.describe("cnp_msg", freed, me, nodes))
        self.assertEqual(narrate.columns("cnp_msg", freed, me, nodes)["message"], "Capacity freed")
        self.assertIn("is stopping", narrate.describe("cnp_msg", msg("release", reason="holder_stopped"),
                                                      "Hospital A", nodes))
        self.assertIn("no longer running", narrate.describe(
            "cnp_msg", msg("failure", reason="component_gone"), me, nodes))
        rel = {"reason": "lease_expired", "node": "cloud-1", "state": "occupied"}
        self.assertIn("stopped renewing", narrate.describe("cnp_release", rel, me, nodes))
        self.assertIn("is stopping", narrate.describe(
            "cnp_shutdown", {"released": ["c"], "failed": [], "rejected": []}, me, nodes))
        self.assertIn("restored", narrate.describe(
            "cnp_occupied", {"node": "cloud-1", "holder": "agent_a@x", "adopted": True}, me, nodes))
        self.assertIn("ended", narrate.describe(
            "cnp_contract_broken", {"contract": {"component": "analysis", "node": "cloud-1"},
                                    "participant": "agent_cloud@x", "reason": "host_stopped"},
            "Hospital A", nodes))
        self.assertIn("none of them", narrate.describe(
            "cnp_cfp_skipped", {"component": "analysis", "origin": "fog-2"}, me, nodes))
        self.assertIn("3 in a row", narrate.describe(
            "cnp_no_award", {"component": "analysis", "proposals": 0, "refusals": 1, "streak": 3},
            me, nodes))


if __name__ == "__main__":
    unittest.main()
