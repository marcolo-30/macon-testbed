"""Tests of the proactive building blocks: predict_features, predict_tree and the
proactive policies (stub agent; no Kubernetes, Prometheus or XMPP).

Run from agent/:  python3 -m unittest tests.test_predict -v
The features and the tree need only the standard library; the policy tests need
the agent's dependencies (spade, for cnp.py) and are skipped without them.
"""
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AGENT_DIR)

import predict_features as pf  # noqa: E402
from predict_tree import FORMAT, TreeModel  # noqa: E402


def sample(qos, arrivals=10.0, offered=0.5, cpu=0.5, cap=2.0, stage=6.0, node="fog-1"):
    return {"qos": qos, "arrivals_per_min": arrivals, "offered_now_cores": offered,
            "node_cpu_cores": cpu, "capacity_cores": cap, "stage_s": stage, "node": node}


def history_of(samples, step=5.0, t0=1000.0):
    h = pf.History()
    for i, s in enumerate(samples):
        h.add(t0 + i * step, s)
    return h


class Slope(unittest.TestCase):
    def test_exact_on_a_line(self):
        self.assertAlmostEqual(pf.slope([(0, 1.0), (5, 0.9), (10, 0.8), (15, 0.7)]), -0.02)

    def test_needs_points(self):
        self.assertIsNone(pf.slope([(0, 1.0), (5, 0.9)]))
        self.assertIsNone(pf.slope([(5, 1.0), (5, 0.9), (5, 0.8)]))


class HistoryTest(unittest.TestCase):
    def test_trims_old_samples_and_requires_increasing_time(self):
        h = pf.History(keep_s=20)
        for t in range(0, 50, 5):
            h.add(t, sample(1.0))
        self.assertEqual([t for t, _ in h.items], [25, 30, 35, 40, 45])
        with self.assertRaises(ValueError):
            h.add(45, sample(1.0))

    def test_nan_and_missing_are_none(self):
        h = history_of([sample(float("nan"))])
        self.assertIsNone(h.items[-1][1]["qos"])
        h.add(2000, {"qos": "0.5"})
        self.assertEqual(h.items[-1][1]["qos"], 0.5)
        self.assertIsNone(h.items[-1][1]["stage_s"])

    def test_sample_from_knowledge(self):
        k = {"app_qos": 0.9, "stage_s": {"analysis": 7.0}, "node_cpu_cores": {"fog-1": 1.5},
             "arrivals_per_min": 12.0, "offered_now_cores": None}
        s = pf.sample_from_knowledge(k, "analysis", "fog-1", 2.0)
        self.assertEqual(s, {"qos": 0.9, "arrivals_per_min": 12.0, "offered_now_cores": None,
                             "node_cpu_cores": 1.5, "capacity_cores": 2.0, "stage_s": 7.0,
                             "node": "fog-1"})


class Compute(unittest.TestCase):
    def test_none_until_enough_history_or_without_qos(self):
        self.assertIsNone(pf.compute(history_of([sample(1.0)] * 6)))        # 25 s
        self.assertIsNotNone(pf.compute(history_of([sample(1.0)] * 7)))     # 30 s
        self.assertIsNone(pf.compute(history_of([sample(1.0)] * 7 + [sample(None)])))

    def test_all_features_present_and_float(self):
        f = pf.compute(history_of([sample(1.0)] * 10))
        self.assertEqual(list(f), list(pf.FEATURE_NAMES))
        self.assertTrue(all(isinstance(v, float) for v in f.values()))

    def test_trend_and_projection(self):
        # QoS falls 0.01 per 5 s = -0.12 per minute
        f = pf.compute(history_of([sample(1.0 - 0.01 * i) for i in range(13)]))
        self.assertAlmostEqual(f["qos_slope_30"], -0.12)
        self.assertAlmostEqual(f["qos_slope_60"], -0.12)
        self.assertAlmostEqual(f["qos_min_60"], 0.88)
        self.assertAlmostEqual(pf.trend_projection(f, 30, 60), 0.88 - 0.12)

    def test_load_and_cpu(self):
        f = pf.compute(history_of([sample(1.0, offered=3.0, cpu=1.0)] * 4 +
                                  [sample(1.0, offered=3.0, cpu=1.95)] * 4))
        self.assertAlmostEqual(f["load_ratio"], 1.5)
        self.assertAlmostEqual(f["cpu_util"], 0.975)
        self.assertAlmostEqual(f["cpu_sat_s"], 15.0)        # 4 saturated samples, 5 s apart
        self.assertGreater(f["cpu_slope_30"], 0)

    def test_missing_values_are_carried_forward(self):
        h = history_of([sample(1.0, stage=8.0)] * 7 + [sample(0.9, stage=None, cpu=None)])
        f = pf.compute(h)
        self.assertEqual(f["stage_s"], 8.0)
        self.assertAlmostEqual(f["cpu_util"], 0.25)

    def test_cpu_features_only_from_the_current_node(self):
        h = history_of([sample(1.0, cpu=2.0, cap=2.0, node="fog-1")] * 8 +
                       [sample(1.0, cpu=0.4, cap=4.0, node="cloud-1")])
        f = pf.compute(h)
        self.assertAlmostEqual(f["cpu_util"], 0.1)
        self.assertEqual(f["cpu_sat_s"], 0.0)
        self.assertEqual(f["cpu_slope_30"], 0.0)           # one point on cloud-1: no slope

    def test_since_load_change(self):
        # 5 -> 30 /min at sample 10; vs 15 s earlier the change is visible up to sample 12
        h = history_of([sample(1.0, arrivals=5.0)] * 10 + [sample(1.0, arrivals=30.0)] * 6)
        self.assertEqual(pf.compute(h)["since_load_change_s"], 15.0)
        quiet = history_of([sample(1.0, arrivals=5.0)] * 10)
        self.assertEqual(pf.compute(quiet)["since_load_change_s"], 45.0)  # whole history

    def test_below_cycles(self):
        h = history_of([sample(0.7), sample(0.9), sample(0.7), sample(0.75), sample(0.79)])
        self.assertEqual(pf.below_cycles(h, 0.8), 3)


def tree_json(**extra):
    model = {"format": FORMAT, "features": ["load_ratio", "arrivals_slope_30"],
             "horizon_s": 30, "qos_min": 0.8,
             "nodes": [{"feature": "load_ratio", "threshold": 1.0, "left": 1, "right": 2},
                       {"leaf": True, "p": 0.1, "n": 50},
                       {"feature": "arrivals_slope_30", "threshold": 5.0, "left": 3, "right": 4},
                       {"leaf": True, "p": 0.4, "n": 20},
                       {"leaf": True, "p": 0.9, "n": 30}]}
    model.update(extra)
    return model


class Tree(unittest.TestCase):
    def test_predict_and_threshold_goes_left(self):
        m = TreeModel(tree_json())
        self.assertEqual(m.predict_proba({"load_ratio": 0.5, "arrivals_slope_30": 99}), 0.1)
        self.assertEqual(m.predict_proba({"load_ratio": 1.0, "arrivals_slope_30": 99}), 0.1)
        self.assertEqual(m.predict_proba({"load_ratio": 1.2, "arrivals_slope_30": 5.0}), 0.4)
        self.assertEqual(m.predict_proba({"load_ratio": 1.2, "arrivals_slope_30": 6.0}), 0.9)

    def test_explain(self):
        p, path = TreeModel(tree_json()).explain({"load_ratio": 1.2, "arrivals_slope_30": 6.0})
        self.assertEqual(p, 0.9)
        self.assertEqual(path, ["load_ratio > 1 (1.2)", "arrivals_slope_30 > 5 (6)"])

    def test_missing_feature(self):
        with self.assertRaises(ValueError):
            TreeModel(tree_json()).predict_proba({"load_ratio": 1.2})

    def test_validation(self):
        with self.assertRaises(ValueError):
            TreeModel(tree_json(format="other/1"))
        bad = tree_json()
        bad["nodes"][0]["left"] = 0                        # cycle
        with self.assertRaises(ValueError):
            TreeModel(bad)
        bad = tree_json()
        bad["nodes"][1]["p"] = 1.5
        with self.assertRaises(ValueError):
            TreeModel(bad)
        bad = tree_json()
        bad["nodes"][2]["feature"] = "unknown"
        with self.assertRaises(ValueError):
            TreeModel(bad)

    def test_load_and_committed_models(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(tree_json(), f)
        try:
            self.assertEqual(TreeModel.load(f.name).horizon_s, 30)
        finally:
            os.unlink(f.name)
        models = os.path.join(AGENT_DIR, "..", "ml", "models")
        for name in sorted(os.listdir(models)) if os.path.isdir(models) else []:
            if name.endswith(".json") and not name.endswith("-report.json"):
                m = TreeModel.load(os.path.join(models, name))
                self.assertTrue(set(m.features) <= set(pf.FEATURE_NAMES), name)
                p = m.predict_proba(pf.compute(history_of([sample(1.0)] * 10)))
                self.assertTrue(0.0 <= p <= 1.0)


# --- Policies (need spade for cnp.py) -----------------------------------------------

try:
    import cnp  # noqa: F401
    HAVE_AGENT_DEPS = True
except ImportError:
    HAVE_AGENT_DEPS = False


class StubPolicy:
    params = {}

    def __init__(self, agent):
        self.agent = agent


def load_policy(name, agent, params):
    path = os.path.join(AGENT_DIR, "policies", f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"test_predict_{name.replace(chr(47), chr(95))}", path)
    module = importlib.util.module_from_spec(spec)
    module.Policy = StubPolicy
    spec.loader.exec_module(module)
    policy = module.CustomPolicy(agent)
    policy.params = params
    return policy


def stub_agent():
    return types.SimpleNamespace(
        nodes={"fog-1": {"tier": "fog", "profile": "gateway"},
               "cloud-1": {"tier": "cloud", "profile": "vm"}},
        components={"analysis": {"migrable": True, "tiers": ["fog", "cloud"], "peers": ["broker"]},
                    "broker": {}},
        placement={"analysis": "fog-1", "broker": "fog-1"}, primary="analysis",
        cnp=None, migration_in_flight=False, policies_dir=os.path.join(AGENT_DIR, "policies"),
        knowledge={})


def drive(policy, qos_values, cpu=1.95, offered=3.0, arrivals=30.0):
    """Feed one cycle per QoS value (fake clock, 5 s apart); index of the first action."""
    clock = [0.0]
    import time as time_module
    real = time_module.monotonic
    time_module.monotonic = lambda: clock[0]
    try:
        for i, q in enumerate(qos_values):
            clock[0] = 1000.0 + 5.0 * i
            policy.agent.knowledge = {
                "app_qos": q, "stage_s": {"analysis": 6.0 + i}, "arrivals_per_min": arrivals,
                "node_cpu_cores": {"fog-1": cpu, "cloud-1": 0.1}, "offered_now_cores": offered,
                "offered_cores": offered, "own_cpu_cores": 1.5,
                "link_rtt_ms": {"fog-1->cloud-1": 40.0}}
            if policy.should_migrate():
                return i, policy
        return None, policy
    finally:
        time_module.monotonic = real


@unittest.skipUnless(HAVE_AGENT_DEPS, "agent dependencies (spade) not installed")
class Policies(unittest.TestCase):
    FALL = [1.0] * 8 + [0.97, 0.94, 0.91, 0.88, 0.85, 0.82, 0.78, 0.75, 0.72, 0.7, 0.7]

    def test_reactive_waits_for_three_cycles_below(self):
        i, p = drive(load_policy("legacy/qos_threshold", stub_agent(), {}), self.FALL)
        self.assertEqual(i, self.FALL.index(0.78) + 2)
        self.assertIn("for 3 cycles", p.why)

    def test_trend_acts_before_the_breach(self):
        i, p = drive(load_policy("legacy/proactive_trend", stub_agent(), {}), self.FALL)
        self.assertIsNotNone(i)
        self.assertLess(i, self.FALL.index(0.78))
        self.assertTrue(p.why.startswith("proactive (trend)"))
        self.assertEqual((p.next_component, p.next_node), ("analysis", "cloud-1"))

    def test_trend_quiet_when_flat(self):
        i, _ = drive(load_policy("legacy/proactive_trend", stub_agent(), {}), [0.95] * 30, cpu=0.5, offered=0.5)
        self.assertIsNone(i)

    def test_tree_acts_on_its_rule_and_disarms(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "m.json")
            json.dump(tree_json(), open(path, "w"))
            policy = load_policy("legacy/proactive_tree", stub_agent(), {"model": path})
            # load_ratio 1.5 > 1, arrivals rising fast: P = 0.9 from the 7th cycle on
            ramp = [1.0] * 12
            clock = [0.0]
            import time as time_module
            real = time_module.monotonic
            time_module.monotonic = lambda: clock[0]
            try:
                fired = []
                for i, q in enumerate(ramp):
                    clock[0] = 1000.0 + 5.0 * i
                    policy.agent.knowledge = {
                        "app_qos": q, "stage_s": {"analysis": 6.0}, "arrivals_per_min": 5.0 + 5 * i,
                        "node_cpu_cores": {"fog-1": 1.0, "cloud-1": 0.1}, "offered_now_cores": 3.0,
                        "offered_cores": 3.0, "own_cpu_cores": 0.9,
                        "link_rtt_ms": {"fog-1->cloud-1": 40.0}}
                    if policy.should_migrate():
                        fired.append(i)
            finally:
                time_module.monotonic = real
            self.assertEqual(fired, [6])                    # once: disarmed afterwards
            self.assertIn("P(breach within 30 s) = 0.90", policy.why)

    def test_tree_without_model_falls_back_to_reactive(self):
        p = load_policy("legacy/proactive_tree", stub_agent(), {"model": "/nonexistent.json"})
        i, p = drive(p, self.FALL)
        self.assertEqual(i, self.FALL.index(0.78) + 2)


if __name__ == "__main__":
    unittest.main()


class PickleModel(unittest.TestCase):
    """The .pkl (scikit-learn) and .json (pure Python) models give the same answer.

    Trains a small tree on synthetic rows with ml/train_tree.py's own export and
    save_pickle, so the check needs no application data."""
    ML_DIR = os.path.join(AGENT_DIR, "..", "ml")

    @classmethod
    def setUpClass(cls):
        try:
            import sklearn  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("scikit-learn not installed (agent/requirements-ml.txt)")
        if not os.path.exists(os.path.join(cls.ML_DIR, "train_tree.py")):
            raise unittest.SkipTest("ml/ not available (run with the repo mounted)")
        import random
        sys.path.insert(0, cls.ML_DIR)
        import train_tree
        names = list(pf.FEATURE_NAMES)
        rnd = random.Random(7)
        rows = [{n: rnd.uniform(0, 2) for n in names} for _ in range(600)]
        y = [int(r["load_ratio"] > 0.9 and r["arrivals_slope_30"] > 0.5 or r["cpu_util"] > 1.6) for r in rows]
        tree = train_tree.make_tree(3, 20).fit(train_tree.matrix(rows, names), y)
        cls.tmp = tempfile.mkdtemp()
        js = train_tree.export(tree, names, 30.0, 0.8, {"synthetic": True})
        cls.json_path = os.path.join(cls.tmp, "t.json")
        with open(cls.json_path, "w") as f:
            json.dump(js, f)
        cls.pkl_path = os.path.join(cls.tmp, "t.pkl")
        train_tree.save_pickle(tree, names, 30.0, 0.8, {"synthetic": True}, cls.pkl_path)

    def test_same_probability_decision_and_path(self):
        import random
        from predict_tree import SklearnTreeModel, load_model
        pkl, js = load_model(self.pkl_path), load_model(self.json_path)
        self.assertIsInstance(pkl, SklearnTreeModel)
        self.assertEqual(pkl.features, js.features)
        self.assertEqual(pkl.horizon_s, js.horizon_s)
        th = {}
        for n in js.nodes:                       # values around every split threshold
            if not n.get("leaf"):
                th.setdefault(n["feature"], []).append(n["threshold"])
        rnd, leaves = random.Random(1), set()
        for _ in range(3000):
            f = {}
            for feat in js.features:
                t = rnd.choice(th.get(feat, [0.5]))
                f[feat] = t + rnd.uniform(-1, 1) * (abs(t) + 0.1)
            p1, path1 = pkl.explain(f)
            p2, path2 = js.explain(f)
            self.assertLess(abs(p1 - p2), 1e-4)          # JSON rounds leaf p to 4 decimals
            for p_min in (0.3, 0.5, 0.7):
                if abs(p1 - p_min) > 1e-4:
                    self.assertEqual(p1 >= p_min, p2 >= p_min)
            self.assertEqual([s.split(" (")[0] for s in path1], [s.split(" (")[0] for s in path2])
            leaves.add(tuple(s.split(" (")[0] for s in path2))
        self.assertEqual(len(leaves), sum(1 for n in js.nodes if n.get("leaf")))

    def test_missing_feature(self):
        from predict_tree import load_model
        with self.assertRaises(ValueError):
            load_model(self.pkl_path).predict_proba({})
