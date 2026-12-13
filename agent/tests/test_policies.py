"""Tests of the policy interface (get_required_metrics, should_migrate, select_target_node),
of what the agent does for every policy (placeholders, component choice, offers,
reasons) and of the policies reactive / proactive / passive.

Run from agent/ with the agent's dependencies (e.g. in the agent image):
  python -m unittest tests.test_policies -v
"""
import importlib.util
import json
import os
import sys
import tempfile
import time as time_module
import time
import types
import unittest

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AGENT_DIR)

try:
    import agent as agent_module
    import policy_lib as lib
    HAVE = True
except ImportError:                 # spade not installed
    HAVE = False

AGENT_METHODS = ("fill", "choose_component", "can_offer", "own_metrics", "cnp_request", "explain")


def stub_agent(components=None, placement=None):
    a = types.SimpleNamespace(
        nodes={"edge-1": {"tier": "edge", "profile": "rpi"}, "edge-2": {"tier": "edge", "profile": "rpi"},
               "fog-1": {"tier": "fog", "profile": "gateway"}, "cloud-1": {"tier": "cloud", "profile": "vm"}},
        components=components or {
            "gateway": {"deployment": "gateway"},
            "logic": {"deployment": "logic", "migrable": True, "priority": 1, "cpu_s": 0.03,
                      "tiers": ["edge", "fog", "cloud"], "peers": ["gateway", "store"]},
            "store": {"deployment": "store"}},
        placement=dict(placement or {"gateway": "edge-1", "logic": "edge-1", "store": "fog-1"}),
        knowledge={}, cnp=None, migration_in_flight=False, namespace="app-chain", app_name="chain",
        policies_dir=os.path.join(AGENT_DIR, "policies"), label_keys={},
        home={}, arrived={}, last_seen={}, last_cfp={}, policy_name="test")
    a.primary = "logic"
    a.target_component = "logic"
    for name in AGENT_METHODS:
        setattr(a, name, types.MethodType(getattr(agent_module.ClusterAgent, name), a))
    for c, n in a.placement.items():
        a.home.setdefault(c, n)
    return a


def load(name, agent, params=None):
    path = os.path.join(AGENT_DIR, "policies", f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"test_policies_{name.replace('/', '_')}", path)
    mod = importlib.util.module_from_spec(spec)
    mod.Policy = agent_module.Policy
    spec.loader.exec_module(mod)
    p = mod.CustomPolicy(agent)
    p.params = params or {}
    return p


def knowledge(qos, edge1_cpu=1.0, fog_cpu=0.3, demand=1.05, own=0.9, arrivals=35.0):
    return {"app_qos": qos, "demand_cores": demand, "own_cpu_cores": {"logic": own, "gateway": 0.1},
            "node_cpu_cores": {"edge-1": edge1_cpu, "edge-2": 0.05, "fog-1": fog_cpu, "cloud-1": 0.1},
            "link_rtt_ms": {"edge-1->fog-1": 10.0, "edge-1->edge-2": 20.0, "edge-2->fog-1": 10.0,
                            "edge-1->cloud-1": 50.0, "fog-1->cloud-1": 40.0},
            "arrivals_per_min": arrivals * 60, "offered_now_cores": demand,
            "stage_s": {"logic": 0.5, "gateway": 0.01, "store": 0.01}}


def cycles(policy, ks, step=5.0):
    """Feed knowledge dicts one cycle each (fake clock). [(i, target)] of the decisions."""
    a, clock, out = policy.agent, [0.0], []
    whys = policy.whys = []
    real = time_module.monotonic
    time_module.monotonic = lambda: clock[0]
    try:
        for i, k in enumerate(ks):
            clock[0] = 1000.0 + step * i
            a.knowledge = k
            if policy.should_migrate():
                a.target_component = a.choose_component()
                target = policy.select_target_node()
                out.append((i, target))
                whys.append(policy.why)
                if target and target != lib.REMOTE:          # the agent executes the move
                    a.placement[a.target_component] = target
                    a.arrived[a.target_component] = clock[0]
    finally:
        time_module.monotonic = real
    return out


@unittest.skipUnless(HAVE, "agent dependencies (spade) not installed")
class AgentSide(unittest.TestCase):
    def test_fill_placeholders(self):
        a = stub_agent()
        q = a.fill('max_over_time((sum(rate(app_arrivals_total{app="{app}"}[30s])) * {cpu_s})[5m:15s])')
        self.assertEqual(q["query"], 'max_over_time((sum(rate(app_arrivals_total{app="chain"}[30s])) * 0.03)[5m:15s])')
        self.assertEqual(q["type"], "scalar")
        q = a.fill({"query": '{k8s_namespace_name="{namespace}"} {component}', "type": "per_node"})
        self.assertEqual(q["query"], '{k8s_namespace_name="app-chain"} logic')

    def test_choose_component_by_priority(self):
        comps = {"a": {"migrable": True, "priority": 2}, "b": {"migrable": True, "priority": 1}, "c": {}}
        a = stub_agent(components=comps, placement={"a": "fog-1", "b": "fog-1", "c": "fog-1"})
        self.assertEqual(a.choose_component(), "b")
        comps = {"a": {"migrable": True}, "b": {"migrable": True}}
        a = stub_agent(components=comps, placement={"a": "fog-1", "b": "fog-1"})
        a.knowledge = {"stage_s": {"a": 0.1, "b": 0.9}}
        self.assertEqual(a.choose_component(), "b")             # same priority: slowest stage

    def test_can_offer(self):
        a = stub_agent()
        a.knowledge = {"app_qos": 0.5}
        self.assertFalse(a.can_offer("edge-1"))                 # my app runs there and suffers
        self.assertTrue(a.can_offer("edge-2"))
        a.placement["logic"] = "fog-1"                          # logic left its home edge-1
        self.assertTrue(a.can_offer("edge-1"))
        a.migration_in_flight = True
        self.assertFalse(a.can_offer("edge-2"))

    def test_explain(self):
        a = stub_agent()
        a.knowledge = {"app_qos": 0.42}
        a.policy = types.SimpleNamespace(why="QoS 0.42 < 0.8")
        text = a.explain("logic", "fog-1")
        self.assertIn("app QoS 0.42", text)
        self.assertIn("logic: edge-1 -> fog-1", text)

    def test_policy_metrics_are_filled_and_merged(self):
        a = stub_agent()
        p = load("reactive", a)
        metrics = {**a.own_metrics(), **{n: a.fill(q) for n, q in p.get_required_metrics().items()}}
        self.assertIn("node_cpu_cores", metrics)
        self.assertIn('app="chain"', metrics["app_qos"]["query"])
        self.assertNotIn("{", metrics["demand_cores"]["query"].replace("{app=", ""))


@unittest.skipUnless(HAVE, "agent dependencies (spade) not installed")
class Reactive(unittest.TestCase):
    def test_moves_to_the_fog_at_the_first_check_below(self):
        p = load("reactive", stub_agent())
        out = cycles(p, [knowledge(1.0, edge1_cpu=0.5)] * 3 + [knowledge(0.4)])
        self.assertEqual(out, [(3, "fog-1")])                   # not edge-2: 1 core < demand
        self.assertIn("QoS 0.40 < 0.8", p.why)

    def test_stay_cannot_win_while_qos_is_low(self):
        """Even if the demand is underestimated (all nodes 'fit'), a low QoS caps the
        fit of staying, so the agent leaves the saturated node."""
        p = load("reactive", stub_agent())
        out = cycles(p, [knowledge(0.3, demand=0.3, own=0.3)])
        self.assertEqual(len(out), 1)
        self.assertNotIn(out[0][1], ("edge-1", None))         # it leaves the saturated node

    def test_prefers_headroom_over_a_node_that_fits_barely(self):
        """Demand still ramping (0.8 cores): edge-2 (1 core) fits barely, fog-1 with room."""
        p = load("reactive", stub_agent())
        out = cycles(p, [knowledge(0.6, demand=0.8, own=0.8)])
        self.assertEqual(out, [(0, "fog-1")])

    def test_sustain(self):
        p = load("reactive", stub_agent(), {"sustain": 3})
        out = cycles(p, [knowledge(0.4)] * 3)
        self.assertEqual(out, [(2, "fog-1")])

    def test_goes_home_by_cost_only_when_cheaper(self):
        a = stub_agent(placement={"gateway": "edge-1", "logic": "cloud-1", "store": "fog-1"})
        a.home["logic"] = "fog-1"
        a.components["logic"]["peers"] = ["store"]
        p = load("reactive", a, {"w_res": 0.1, "horizon_s": 120})
        quiet = knowledge(1.0, fog_cpu=0.2, demand=1.0, own=1.0)
        out = cycles(p, [quiet] * 14)                           # min_dwell 60 s first
        self.assertEqual(out[0][1], "fog-1")                    # cloud 4 vs fog 2: back home
        self.assertIn("cheaper at home", p.whys[0])
        a2 = stub_agent(placement={"gateway": "edge-1", "logic": "cloud-1", "store": "fog-1"})
        a2.home["logic"] = "fog-1"
        busy = knowledge(1.0, fog_cpu=0.2, demand=2.5, own=2.5)  # would not fit in fog-1
        self.assertEqual(cycles(load("reactive", a2, {"w_res": 0.1, "horizon_s": 120}), [busy] * 14), [])

    def test_rule_return_uses_the_current_load(self):
        """Back in the quiet period: the 5-min peak (1.1 cores) does not fit edge-1, but
        the load of the last minute (0.2 cores) does; return 'rule' looks at the latter."""
        a = stub_agent(placement={"gateway": "edge-1", "logic": "fog-1", "store": "fog-1"})
        a.home["logic"] = "edge-1"
        quiet = dict(knowledge(1.0, edge1_cpu=0.1, demand=1.0, own=0.2), demand_now_cores=0.2)
        self.assertEqual(cycles(load("reactive", a, {"return": "rule"}), [quiet] * 8)[0][1], "edge-1")
        a2 = stub_agent(placement={"gateway": "edge-1", "logic": "fog-1", "store": "fog-1"})
        a2.home["logic"] = "edge-1"
        self.assertEqual(cycles(load("reactive", a2, {"return": "cost"}), [quiet] * 8), [])

    def test_passive(self):
        p = load("passive", stub_agent())
        self.assertEqual(cycles(p, [knowledge(0.1)] * 5), [])


def tree_model(path):
    """P = 0.9 when load_ratio > 0.5 and arrivals are rising, else 0.1."""
    import predict_tree
    m = {"format": predict_tree.FORMAT, "features": ["load_ratio", "arrivals_slope_30"],
         "horizon_s": 30, "qos_min": 0.8,
         "nodes": [{"feature": "load_ratio", "threshold": 0.5, "left": 1, "right": 2},
                   {"leaf": True, "p": 0.1, "n": 50},
                   {"feature": "arrivals_slope_30", "threshold": 5.0, "left": 3, "right": 4},
                   {"leaf": True, "p": 0.1, "n": 20},
                   {"leaf": True, "p": 0.9, "n": 30}]}
    json.dump(m, open(path, "w"))
    return path


@unittest.skipUnless(HAVE, "agent dependencies (spade) not installed")
class Revisit(unittest.TestCase):
    """two-apps (v0.8): logic went fog-1 -> edge-3 -> fog-1 -> fog-2 -> cloud-1 -> fog-2 -> fog-1."""

    def setUp(self):
        import policy_lib
        self.lib = policy_lib
        self.a = stub_agent(placement={"gateway": "edge-1", "logic": "edge-2", "store": "fog-1"})
        self.a.home["logic"] = "edge-1"
        self.a.knowledge = knowledge(0.3, edge1_cpu=0.2, demand=0.6, own=0.6)

    def target(self, revisit_s):
        node, _ = self.lib.best_node(self.a, "logic", qos=0.3, revisit_s=revisit_s)
        return node

    def test_a_node_just_left_is_not_a_candidate(self):
        self.assertEqual(self.target(300.0), "fog-1")
        self.a.left = {"logic": {"fog-1": time.monotonic() - 10}}
        self.assertNotEqual(self.target(300.0), "fog-1")
        self.assertEqual(self.target(0.0), "fog-1")              # off: as in v0.7

    def test_left_long_ago_or_home_is_allowed(self):
        self.a.left = {"logic": {"fog-1": time.monotonic() - 400}}
        self.assertEqual(self.target(300.0), "fog-1")
        self.a.knowledge["node_cpu_cores"]["fog-1"] = 1.9              # fog-1 full: home is the best
        self.a.left = {"logic": {"edge-1": time.monotonic() - 10}}
        self.assertEqual(self.target(300.0), "edge-1")


class Proactive(unittest.TestCase):
    def test_acts_before_qos_falls_and_only_once_per_alarm(self):
        with tempfile.TemporaryDirectory() as d:
            p = load("proactive", stub_agent(), {"model": tree_model(os.path.join(d, "m.json"))})
            ramp = [knowledge(1.0, edge1_cpu=0.3 + 0.1 * i, demand=0.3 + 0.1 * i, own=0.3 + 0.1 * i,
                              arrivals=10 + 4 * i) for i in range(8)]
            out = cycles(p, ramp)
            self.assertEqual(len(out), 1)
            self.assertEqual(out[0][1], "fog-1")
            self.assertTrue(all(k["app_qos"] == 1.0 for k in ramp[:out[0][0] + 1]))   # QoS still fine
            self.assertIn("P(QoS breach within 30 s) = 0.90", p.whys[0])

    def test_early_alarm_picks_a_node_for_the_load_ahead(self):
        """dash-check7, 1st burst: the alarm fires early in the ramp, when the measured
        demand (0.5-0.6 cores) still fits on edge-2 (1 core). The breach is predicted
        because edge-1 (1 core) will not be enough, so a 1-core node will not be either:
        the target must be fog-1."""
        with tempfile.TemporaryDirectory() as d:
            p = load("proactive", stub_agent(), {"model": tree_model(os.path.join(d, "m.json"))})
            ramp = [knowledge(1.0, edge1_cpu=0.3 + 0.04 * i, demand=0.3 + 0.04 * i, own=0.3 + 0.04 * i,
                              arrivals=10 + 4 * i) for i in range(10)]
            out = cycles(p, ramp)
            self.assertEqual(len(out), 1)
            self.assertLess(ramp[out[0][0]]["demand_cores"] * 1.1 * 1.3, 0.95)   # edge-2 "fits" the demand seen
            self.assertEqual(out[0][1], "fog-1")

    def test_quiet_without_alarm(self):
        with tempfile.TemporaryDirectory() as d:
            p = load("proactive", stub_agent(), {"model": tree_model(os.path.join(d, "m.json"))})
            self.assertEqual(cycles(p, [knowledge(1.0, edge1_cpu=0.2, demand=0.2, own=0.2, arrivals=6)] * 10), [])

    def test_rule_return(self):
        with tempfile.TemporaryDirectory() as d:
            a = stub_agent(placement={"gateway": "edge-1", "logic": "fog-1", "store": "fog-1"})
            a.home["logic"] = "edge-1"
            p = load("proactive", a, {"model": tree_model(os.path.join(d, "m.json")), "return": "rule"})
            quiet = dict(knowledge(1.0, edge1_cpu=0.1, demand=0.2, own=0.2, arrivals=6), demand_now_cores=0.2)
            self.assertEqual(cycles(p, [quiet] * 8)[0][1], "edge-1")

    def test_needs_a_model(self):
        p = load("proactive", stub_agent())
        with self.assertRaises(ValueError):
            p.load()


if __name__ == "__main__":
    unittest.main()
