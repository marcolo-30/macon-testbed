"""Tests of the cost-based return home (agent/placement_cost.py, return_mode "cost").

Run from agent/:  python3 -m unittest tests.test_cost -v
The policy tests need the agent's dependencies (spade, for cnp.py).
"""
import json
import os
import sys
import tempfile
import time as time_module
import unittest

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AGENT_DIR)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import placement_cost  # noqa: E402
from test_predict import HAVE_AGENT_DEPS, load_policy, stub_agent, tree_json  # noqa: E402

W = {"w_slo": 1.0, "w_mig": 10.0, "w_res": 0.05, "downtime_s": 5.0}


class Compare(unittest.TestCase):
    def test_numbers(self):
        d = placement_cost.compare(here={"price": 4.0, "p_breach": 0.0}, home={"price": 2.0, "p_breach": 0.0},
                                   cores=1.0, horizon_s=120.0, **W)
        self.assertAlmostEqual(d["stay"], 0.05 * 4 * 1 * 120)            # 24
        self.assertAlmostEqual(d["move"], 10 + 5)
        self.assertAlmostEqual(d["home"], 0.05 * 2 * 1 * 120 + 15)       # 27
        self.assertFalse(d["go"])                                        # saving 12 < move 15

    def test_cheaper_home_wins_over_a_longer_horizon(self):
        d = placement_cost.compare(here={"price": 4.0, "p_breach": 0.0}, home={"price": 2.0, "p_breach": 0.0},
                                   cores=1.0, horizon_s=300.0, **W)
        self.assertTrue(d["go"])                                         # 60 vs 30 + 15

    def test_expected_breach_at_home_keeps_it_away(self):
        d = placement_cost.compare(here={"price": 4.0, "p_breach": 0.0}, home={"price": 2.0, "p_breach": 0.9},
                                   cores=1.0, horizon_s=300.0, **W)
        self.assertFalse(d["go"])

    def test_margin(self):
        d = placement_cost.compare(here={"price": 4.0, "p_breach": 0.0}, home={"price": 2.0, "p_breach": 0.0},
                                   cores=1.0, horizon_s=300.0, cost_margin=20.0, **W)
        self.assertFalse(d["go"])                                        # 45 + 20 > 60


def run_cycles(policy, cycles):
    """cycles: list of (placement of analysis, knowledge dict). Index of each action."""
    clock, acted = [0.0], []
    real = time_module.monotonic
    time_module.monotonic = lambda: clock[0]
    try:
        for i, (where, k) in enumerate(cycles):
            clock[0] = 1000.0 + 5.0 * i
            policy.agent.placement["analysis"] = where
            policy.agent.knowledge = k
            if policy.should_migrate():
                acted.append((i, policy.next_node))
    finally:
        time_module.monotonic = real
    return acted


def knowledge(qos, home_cpu, offered, own=0.6, arrivals=10.0):
    return {"app_qos": qos, "stage_s": {"analysis": 6.0}, "arrivals_per_min": arrivals,
            "node_cpu_cores": {"fog-1": home_cpu, "cloud-1": own + 0.05},
            "offered_now_cores": offered, "offered_cores": offered, "own_cpu_cores": own,
            "link_rtt_ms": {"fog-1->cloud-1": 40.0}}


@unittest.skipUnless(HAVE_AGENT_DEPS, "agent dependencies (spade) not installed")
class CostReturn(unittest.TestCase):
    PARAMS = {"return_mode": "cost", "w_res": 0.05, "cost_horizon_s": 300.0, "min_dwell_s": 30.0}

    def away(self, n, k):
        """First cycle on fog-1 (sets home), then n cycles on cloud-1."""
        return [("fog-1", knowledge(1.0, 0.8, 0.5))] + [("cloud-1", k)] * n

    def test_returns_when_home_has_room(self):
        p = load_policy("legacy/qos_threshold", stub_agent(), dict(self.PARAMS))
        # 0.8 cores over 300 s: cloud 48 vs fog 24 + move 15
        acted = run_cycles(p, self.away(10, knowledge(1.0, home_cpu=0.2, offered=0.8)))
        self.assertTrue(acted)
        self.assertEqual(acted[0][1], "fog-1")
        self.assertGreaterEqual(acted[0][0], 1 + 30 / 5)                 # after min_dwell_s
        self.assertIn("cost: stay", p.why)

    def test_stays_while_the_load_would_not_fit_at_home(self):
        p = load_policy("legacy/qos_threshold", stub_agent(), dict(self.PARAMS))
        acted = run_cycles(p, self.away(20, knowledge(1.0, home_cpu=0.2, offered=2.5)))
        self.assertEqual(acted, [])                                      # 2.5 cores > 1.8 free at home

    def test_rule_mode_returns_anyway(self):
        params = dict(self.PARAMS, return_mode="rule")
        p = load_policy("legacy/qos_threshold", stub_agent(), params)
        acted = run_cycles(p, self.away(20, knowledge(1.0, home_cpu=0.2, offered=2.5)))
        self.assertTrue(acted)                                           # the old rule ignores the load

    def test_proactive_tree_uses_its_model_at_home(self):
        """The model says P(breach) = 0.9 when load_ratio > 1: offered 3 cores at a
        2-core home -> stays on the cloud; offered 1 core -> goes home."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "m.json")
            json.dump(tree_json(), open(path, "w"))
            for offered, expect_home in ((3.0, False), (1.0, True)):
                params = dict(self.PARAMS, model=path)
                p = load_policy("legacy/proactive_tree", stub_agent(), params)
                ks = [knowledge(1.0, home_cpu=0.1, offered=offered, own=min(offered, 1.0))] * 12
                acted = run_cycles(p, [("fog-1", knowledge(1.0, 0.8, 0.5))] + [("cloud-1", k) for k in ks])
                went_home = any(node == "fog-1" for _, node in acted)
                self.assertEqual(went_home, expect_home, f"offered {offered}: {acted} {p.why}")

    def test_tree_breach_prob_is_zero_where_the_load_fits(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "m.json")
            json.dump(tree_json(), open(path, "w"))
            p = load_policy("legacy/proactive_tree", stub_agent(), {"model": path})
            p.agent.placement["analysis"] = "cloud-1"
            from predict_tree import load_model
            p.model = load_model(path)
            for i in range(8):                               # history for the features
                p.agent.knowledge = knowledge(1.0, home_cpu=0.1, offered=2.5, own=2.5, arrivals=10.0 + 20 * i)
                p.observe()
            self.assertEqual(p.breach_prob("analysis", "cloud-1", "cloud-1"), 0.0)    # 2.5 fits in 4
            self.assertGreater(p.breach_prob("analysis", "fog-1", "cloud-1"), 0.5)   # 2.5 > 1.9 free at home

    def test_rearmed_after_a_move(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "m.json")
            json.dump(tree_json(), open(path, "w"))
            p = load_policy("legacy/proactive_tree", stub_agent(), {"model": path})
            p.armed = False
            p.watched_node = "fog-1"
            p.agent.placement["analysis"] = "cloud-1"
            p.agent.knowledge = knowledge(1.0, 0.2, 0.5)
            p.observe()
            self.assertTrue(p.armed)


if __name__ == "__main__":
    unittest.main()
