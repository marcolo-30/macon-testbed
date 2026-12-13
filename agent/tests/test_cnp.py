"""Contract Net tests (no Kubernetes, no Prometheus: knowledge and executor are stubs).

Run from agent/ with the agent's dependencies (e.g. in the agent image):
    python -m unittest discover -s tests -v

* PureLogic, QosCnpPolicy: no XMPP.
* OverXmpp: three SPADE agents talk through the testbed's ejabberd
  (XMPP_HOST, default 127.0.0.1:5222; domain XMPP_DOMAIN, default macon.local).
  Skipped if ejabberd is not reachable. Accounts test_cnp_site_a,
  test_cnp_site_b and test_cnp_cloud (password test-cnp) are auto-registered.
  ejabberd allows one in-band registration per source IP every 10 minutes
  (registration_timeout), so the first run may fail to register all three;
  register them once from separate client IPs or wait and run again.
"""
import asyncio
import importlib.util
import os
import socket
import sys
import time
import types
import unittest
import uuid

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AGENT_DIR)

import cnp  # noqa: E402

XMPP_HOST = os.environ.get("XMPP_HOST", "127.0.0.1")
XMPP_DOMAIN = os.environ.get("XMPP_DOMAIN", "macon.local")

NODES = {"fog-1": {"tier": "fog", "profile": "gateway"},
         "fog-2": {"tier": "fog", "profile": "gateway"},
         "cloud-1": {"tier": "cloud", "profile": "vm"}}
RTT = {"fog-1->fog-2": 20.0, "fog-1->cloud-1": 40.0, "fog-2->cloud-1": 40.0}


def cfp(demand, origin="fog-1", tiers=("fog", "cloud"), peers=("fog-1", "cloud-1")):
    return {"component": "analysis", "demand_cores": demand, "state_mib": 10,
            "tiers": list(tiers), "origin": origin, "peer_nodes": list(peers),
            "deadline": time.time() + 5}


def candidate(node, measured, occupied=0.0, pending=0.0, rtt=30.0):
    info = NODES[node]
    return {"node": node, "tier": info["tier"], "profile": info["profile"],
            "capacity": cnp.DEFAULT_CAPACITY[info["profile"]], "measured": measured,
            "occupied": occupied, "pending": pending, "margin": 0.2,
            "rtt_peers_ms": rtt, "rtt_origin_ms": rtt}


class PureLogic(unittest.TestCase):

    def test_reservation_lifecycle(self):
        r = cnp.Reservations()
        r.add("c1", "cloud-1", 2.7, "a@x", "analysis", ttl_s=20, now=0)
        self.assertEqual(r.cores("cloud-1", ("proposed",)), 2.7)
        self.assertIsNone(r.accept("c1", 240, now=21))            # TTL over
        self.assertTrue(r.accept("c1", 240, now=10))
        self.assertIsNone(r.accept("c1", 240, now=11))            # only once
        self.assertTrue(r.occupy("c1"))
        self.assertEqual(r.expire(now=10_000), [])                 # occupied: no TTL
        self.assertEqual(r.cores("cloud-1", ("occupied",)), 2.7)
        self.assertEqual(r.drop("c1")["state"], "occupied")
        r.add("c2", "cloud-1", 1.0, "b@x", "analysis", ttl_s=1, now=0)
        self.assertEqual([c for c, _ in r.expire(now=2)], ["c2"])

    def test_free_cores(self):
        self.assertAlmostEqual(cnp.free_cores(4, 0.3, 0, 0, 0.2), 3.5)
        self.assertAlmostEqual(cnp.free_cores(4, 0.3, 0, 2.7, 0.2), 0.8)   # pending counts
        self.assertAlmostEqual(cnp.free_cores(4, 3.0, 2.7, 0, 0.2), 0.8)   # occupied already measured
        self.assertAlmostEqual(cnp.free_cores(4, 0.5, 2.7, 0, 0.2), 1.1)   # occupied, not loaded yet

    def test_build_proposal(self):
        p, why = cnp.build_proposal(cfp(2.7), [candidate("cloud-1", 0.3)], min_fit=1.0)
        self.assertEqual((p["node"], p["fit"], p["free_cores"]), ("cloud-1", 1.0, 3.5))
        p, why = cnp.build_proposal(cfp(2.7), [candidate("fog-2", 0.5)], min_fit=1.0)
        self.assertEqual((p, why), (None, "no_capacity"))
        p, why = cnp.build_proposal(cfp(1.0, tiers=["cloud"]), [candidate("fog-2", 0.5)], 1.0)
        self.assertEqual((p, why), (None, "tier_not_allowed"))
        p, why = cnp.build_proposal(cfp(1.0), [candidate("fog-1", 0.1)], 1.0)
        self.assertEqual((p, why), (None, "origin_node"))
        p, why = cnp.build_proposal(cfp(1.0), [candidate("cloud-1", None)], 1.0)
        self.assertEqual((p, why), (None, "no_cpu_metric"))
        p, why = cnp.build_proposal(cfp(2.7), [candidate("fog-2", 0.5)], min_fit=0.4)
        self.assertEqual(p["node"], "fog-2")                         # partial fit allowed

    def test_no_double_booking(self):
        """Two CFPs for 2.7 cores on the same 4-core node: only the first fits."""
        r = cnp.Reservations()

        def offer(conv):
            c = candidate("cloud-1", 0.3, pending=r.cores("cloud-1", ("proposed", "accepted")))
            p, why = cnp.build_proposal(cfp(2.7), [c], 1.0)
            if p:
                r.add(conv, p["node"], 2.7, conv, "analysis", 20, 0)
            return p, why
        self.assertEqual(offer("a")[0]["node"], "cloud-1")
        self.assertEqual(offer("b"), (None, "no_capacity"))
        r.drop("a")                                                  # rejected -> free again
        self.assertEqual(offer("c")[0]["node"], "cloud-1")

    def test_select(self):
        w = cnp.DEFAULT_WEIGHTS
        fog = {"node": "fog-2", "tier": "fog", "fit": 1.0, "rtt_peers_ms": 30, "reserved_until": 100}
        cloud = {"node": "cloud-1", "tier": "cloud", "fit": 1.0, "rtt_peers_ms": 20, "reserved_until": 100}
        best, scores = cnp.select({"b": fog, "c": cloud}, w, None, now=0)
        self.assertEqual(best, "b")                                  # 0.755 vs 0.67
        self.assertEqual(scores, {"b": 0.755, "c": 0.67})
        self.assertEqual(cnp.select({"b": fog, "c": cloud}, w, 0.8, now=0)[0], None)
        self.assertEqual(cnp.select({"b": fog, "c": cloud}, w, None, now=200)[0], None)  # expired


def load_policy(name, agent):
    import agent as agent_module   # Policy base class (imports spade, kubernetes, httpx)
    path = os.path.join(AGENT_DIR, "policies", f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"test_policy_{name}", path)
    module = importlib.util.module_from_spec(spec)
    module.Policy = agent_module.Policy
    spec.loader.exec_module(module)
    policy = module.CustomPolicy(agent)
    policy.params = {}
    return policy


class QosCnpPolicy(unittest.TestCase):

    def fake_agent(self, offer, peers):
        agent = types.SimpleNamespace(
            jid="site_a@macon.local", nodes=NODES, migration_in_flight=False,
            knowledge={"node_cpu_cores": {"fog-1": 1.8, "fog-2": 1.9, "cloud-1": 0.3},
                       "link_rtt_ms": RTT},
            components={"analysis": {"migrable": True, "tiers": ["fog", "cloud"],
                                     "peers": ["broker", "archive"], "state_mib": 10},
                        "broker": {}, "archive": {}},
            placement={"analysis": "fog-1", "broker": "fog-1", "archive": "cloud-1"})
        agent.cnp = cnp.ContractNet(agent, lambda *a, **k: None, peers=peers, offer_nodes=offer)
        return agent

    def test_remote_when_site_is_full(self):
        policy = load_policy("legacy/qos_cnp", self.fake_agent(["fog-1"], ["b@macon.local"]))
        target, scores = policy.pick_node("analysis", 1.5)          # demand 2.7 cores
        self.assertEqual(target, cnp.REMOTE)
        req = policy.cnp_request("analysis")
        self.assertEqual((req["demand_cores"], req["origin"], req["peer_nodes"], req["state_mib"]),
                         (2.7, "fog-1", ["fog-1", "cloud-1"], 10))
        self.assertAlmostEqual(req["min_score"], scores["fog-1"] + 0.05)

    def test_local_when_site_fits(self):
        policy = load_policy("legacy/qos_cnp", self.fake_agent(["fog-1", "cloud-1"], ["b@macon.local"]))
        self.assertEqual(policy.pick_node("analysis", 1.5)[0], "cloud-1")
        # The same node, already promised to another agent, no longer fits.
        policy.agent.cnp.reservations.add("x", "cloud-1", 2.7, "b@macon.local", "analysis", 20,
                                          time.time())
        self.assertEqual(policy.pick_node("analysis", 1.5)[0], cnp.REMOTE)

    def test_can_offer(self):
        policy = load_policy("legacy/qos_cnp", self.fake_agent(["fog-1"], ["b@macon.local"]))
        policy.home = {"analysis": "fog-1"}
        self.assertTrue(policy.can_offer("fog-1"))
        policy.agent.placement["analysis"] = "cloud-1"               # away: lend home (default)
        self.assertTrue(policy.can_offer("fog-1"))
        policy.params = {"lend_home": False}                         # away: keep home free
        self.assertFalse(policy.can_offer("fog-1"))


# --- Over XMPP ------------------------------------------------------------------

def xmpp_up():
    try:
        socket.create_connection((XMPP_HOST, 5222), timeout=2).close()
        return True
    except OSError:
        return False


async def until(predicate, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        await asyncio.sleep(0.1)
    return False


@unittest.skipUnless(xmpp_up(), f"ejabberd not reachable at {XMPP_HOST}:5222")
class OverXmpp(unittest.TestCase):

    def test_contract_net(self):
        asyncio.run(self.scenarios())

    async def scenarios(self):
        import spade
        from spade.behaviour import OneShotBehaviour
        from spade.template import Template

        class StubAgent(spade.agent.Agent):
            """Only the Contract Net roles; knowledge is shared and set by the test."""

            def __init__(self, name, offer, peers, knowledge):
                super().__init__(jid(name), "test-cnp", verify_security=False)
                self.offer, self.peer_jids, self.knowledge = offer, peers, knowledge
                self.nodes, self.log_events = NODES, []  # 'events' is SPADE's (4.3+)
                self.policy = types.SimpleNamespace(can_offer=lambda node: True)

            async def _async_connect(self, *args, **kwargs):
                # Same as ClusterAgent (PLAIN without TLS), but to XMPP_HOST: the
                # host does not resolve macon.local.
                self.client["feature_mechanisms"].config["unencrypted_plain"] = True
                connect = self.client.connect
                self.client.connect = lambda host=None, port=5222, **kw: connect(
                    host=XMPP_HOST, port=port, **kw)
                await super()._async_connect(*args, **kwargs)

            async def setup(self):
                self.cnp = cnp.ContractNet(
                    self, lambda kind, **f: self.log_events.append((time.monotonic(), kind, f)),
                    peers=self.peer_jids, offer_nodes=self.offer)
                self.cnp.start()

            def kinds(self, kind, **match):
                return [f for _, k, f in self.log_events
                        if k == kind and all(f.get(x) == v for x, v in match.items())]

        class Call(OneShotBehaviour):
            def __init__(self, fn):
                super().__init__()
                self.fn, self.result = fn, None

            async def run(self):
                self.result = await self.fn(self)

        async def call(agent, fn):
            b = Call(fn)
            agent.add_behaviour(b, Template(metadata={"protocol": "none"}))   # receives nothing
            await b.join()
            return b.result

        tag = uuid.uuid4().hex[:6]
        jid = lambda n: f"test_cnp_{n}@{XMPP_DOMAIN}"
        knowledge = {"node_cpu_cores": {"fog-1": 1.9, "fog-2": 0.5, "cloud-1": 0.3},
                     "link_rtt_ms": RTT}
        a = StubAgent("site_a", ["fog-1"], [jid("site_b"), jid("cloud")], knowledge)
        b = StubAgent("site_b", ["fog-2"], [jid("site_a"), jid("cloud")], knowledge)
        c = StubAgent("cloud", ["cloud-1"], [], knowledge)
        agents = []

        def request(demand, origin):
            return {"component": "analysis", "demand_cores": demand, "state_mib": 10,
                    "tiers": ["fog", "cloud"], "origin": origin,
                    "peer_nodes": [origin, "cloud-1"], "min_score": None}

        try:
            for ag in (a, b, c):
                await ag.start(auto_register=True)
                agents.append(ag)
            for ag in agents:   # force every message through ejabberd, not the in-process container
                ag.container.unregister(str(ag.jid))
            await asyncio.sleep(1)

            # 1. Two proposals; the best (fog-2: lower tier cost) is accepted, cloud rejected.
            node = await call(a, lambda beh: a.cnp.negotiate(beh, request(1.0, "fog-1")))
            self.assertEqual(node, "fog-2")
            award = a.kinds("cnp_award")[-1]
            self.assertEqual((award["proposals"], award["refusals"], award["participant"]),
                             (2, 0, jid("site_b")))
            self.assertTrue(await until(lambda: not c.cnp.reservations.items))
            self.assertEqual(c.kinds("cnp_release")[-1]["reason"], "rejected")
            self.assertTrue(await until(lambda: any(
                r["state"] == "accepted" for r in b.cnp.reservations.items.values())))
            # Executor stub: migration ok -> INFORM done -> occupied on fog-2.
            await call(a, lambda beh: a.cnp.after_migration(beh, "analysis", "fog-1", "fog-2", True))
            self.assertTrue(await until(lambda: [r["state"] for r in b.cnp.reservations.items.values()]
                                        == ["occupied"]))
            # Back home -> RELEASE -> fog-2 free again.
            await call(a, lambda beh: a.cnp.after_migration(beh, "analysis", "fog-2", "fog-1", True))
            self.assertTrue(await until(lambda: not b.cnp.reservations.items))
            self.assertEqual(b.kinds("cnp_release")[-1]["reason"], "released")
            self.assertEqual(a.cnp.contracts, {})

            # 2. Both sites at their peak ask at once for 2.7 cores; fogs are busy.
            knowledge["node_cpu_cores"]["fog-2"] = 1.9
            ra, rb = await asyncio.gather(
                call(a, lambda beh: a.cnp.negotiate(beh, request(2.7, "fog-1"))),
                call(b, lambda beh: b.cnp.negotiate(beh, request(2.7, "fog-2"))))
            self.assertEqual({ra, rb}, {"cloud-1", None})   # one wins, one gets none
            self.assertTrue(await until(lambda: [(r["cores"], r["state"]) for r in
                                                 c.cnp.reservations.items.values()]
                                        == [(2.7, "accepted")]))
            winner, loser = (a, b) if ra else (b, a)
            self.assertEqual(loser.kinds("cnp_no_award")[-1]["refusals"], 2)
            self.assertIn("no_capacity", [f["body"]["reason"] for f in
                                          loser.kinds("cnp_msg", dir="in", performative="refuse")])
            # Executor stub: migration failed -> FAILURE -> cloud-1 free.
            origin = "fog-1" if winner is a else "fog-2"
            await call(winner, lambda beh: winner.cnp.after_migration(
                beh, "analysis", origin, "cloud-1", False))
            self.assertTrue(await until(lambda: not c.cnp.reservations.items))
            self.assertEqual(c.kinds("cnp_release")[-1]["reason"], "failure")

            # 3. A PROPOSE never answered: the reservation expires after the TTL.
            c.cnp.ttl_s = 1.0
            conv = f"test-ttl-{tag}"

            async def silent_cfp(beh):
                a.cnp.inbox[conv] = asyncio.Queue()   # swallow the reply, never answer
                body = {**request(1.0, "fog-1"), "deadline": time.time() + 5}
                await a.cnp.send(beh, jid("cloud"), "cfp", conv, body, "initiator")
            await call(a, silent_cfp)
            self.assertTrue(await until(lambda: conv in c.cnp.reservations.items))
            reserved = time.monotonic()
            self.assertTrue(await until(lambda: conv not in c.cnp.reservations.items, timeout=5))
            self.assertGreaterEqual(time.monotonic() - reserved, 0.5)
            self.assertEqual(c.kinds("cnp_release", conv=conv)[0]["reason"], "expired")
            a.cnp.inbox.pop(conv, None)

            # 4. A PROPOSE after the deadline is rejected at once (no inbox for it).
            c.cnp.ttl_s = 20.0
            conv = f"test-late-{tag}"

            async def late_cfp(beh):
                body = {**request(1.0, "fog-1"), "deadline": time.time() + 5}
                await a.cnp.send(beh, jid("cloud"), "cfp", conv, body, "initiator")
            await call(a, late_cfp)
            self.assertTrue(await until(lambda: c.kinds("cnp_release", conv=conv)))
            self.assertEqual(c.kinds("cnp_release", conv=conv)[0]["reason"], "rejected")

            msgs = sum(len(ag.kinds("cnp_msg", dir="out")) for ag in agents)
            print(f"\n[OverXmpp] {msgs} messages sent over ejabberd in 4 scenarios")
        finally:
            for ag in agents:
                await ag.stop()


if __name__ == "__main__":
    unittest.main()
