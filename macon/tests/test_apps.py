"""Unit tests of the application renderers (macon/apps) and the shared QoS window.

  python3 -m unittest discover -s macon/tests -t .
"""
import filecmp
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from macon.apps import common, qos_app, ubench
from macon.apps.common import RenderError

REPO = common.REPO
sys.path.insert(0, str(REPO / "apps" / "ubench"))
import qoswindow  # noqa: E402


def scenario(clouds=1):
    """fog-1 {edges: 2}, fog-2 {edges: 1}, d1 = fog-1, d2 = fog-2 (docs/scenario.md example)."""
    nodes = [{"name": "edge-1", "tier": "edge", "parent": "fog-1", "domain": "d1"},
             {"name": "edge-2", "tier": "edge", "parent": "fog-1", "domain": "d1"},
             {"name": "edge-3", "tier": "edge", "parent": "fog-2", "domain": "d2"},
             {"name": "fog-1", "tier": "fog", "parent": None, "domain": "d1"},
             {"name": "fog-2", "tier": "fog", "parent": None, "domain": "d2"}]
    nodes += [{"name": f"cloud-{i}", "tier": "cloud", "parent": None, "domain": None}
              for i in range(1, clouds + 1)]
    return {"name": "t", "nodes": nodes,
            "domains": {"d1": {"fogs": ["fog-1"], "nodes": ["fog-1", "edge-1", "edge-2"]},
                        "d2": {"fogs": ["fog-2"], "nodes": ["fog-2", "edge-3"]}},
            "clouds": [n["name"] for n in nodes if n["tier"] == "cloud"],
            "apps": [], "agents": {}, "arms": ["none"], "seeds": [1], "path": "/x/t.yaml"}


def app(name, type_, domain="d1", spec=None, qos=None, load=None, params=None):
    return {"name": name, "type": type_, "domain": domain, "namespace": f"app-{name}", "spec": spec,
            "qos": qos or {"kind": "simple", "slo_ms": 300},
            "load": load or {"profile": "ramp", "seed": 1, "scale": 1.0}, "params": params or {}}


def objs(docs):
    return [yaml.safe_load(d) for d in docs]


def by_kind(objects, kind):
    return {o["metadata"]["name"]: o for o in objects if o["kind"] == kind}


def env_of(dep):
    return {e["name"]: e.get("value") for e in dep["spec"]["template"]["spec"]["containers"][0]["env"]}


def node_of(dep):
    return dep["spec"]["template"]["spec"]["nodeSelector"]["continuum/name"]


class TestQosWindow(unittest.TestCase):
    def test_simple(self):
        q = qoswindow.QosWindow({"kind": "simple", "slo_ms": 100}, window_s=30)
        self.assertEqual(q.compute(now=0)[0], 1.0)                 # idle window
        for i, (lat, ok) in enumerate([(0.05, True), (0.05, True), (0.5, True), (0.05, False)]):
            q.finish(q.arrive(now=i), ok, now=i + lat)
        qos, terms = q.compute(now=5)
        self.assertAlmostEqual(qos, 0.5)                           # 2 of 4 within and ok
        self.assertEqual(set(terms), {"latency"})

    def test_overdue_inflight_counts_outside(self):
        q = qoswindow.QosWindow({"kind": "simple", "slo_ms": 100})
        q.finish(q.arrive(now=0), True, now=0.01)
        q.arrive(now=1)                                            # never finishes
        self.assertAlmostEqual(q.compute(now=1.05)[0], 1.0)        # not overdue yet
        self.assertAlmostEqual(q.compute(now=2)[0], 0.5)

    def test_window_slides(self):
        q = qoswindow.QosWindow({"kind": "simple", "slo_ms": 100}, window_s=30)
        q.finish(q.arrive(now=0), False, now=0.01)
        self.assertEqual(q.compute(now=10)[0], 0.0)
        self.assertEqual(q.compute(now=40)[0], 1.0)

    def test_composite(self):
        spec = {"kind": "composite", "terms": [{"metric": "latency", "slo_ms": 100, "weight": 6},
                                               {"metric": "throughput", "weight": 3},
                                               {"metric": "errors", "weight": 1}]}
        q = qoswindow.QosWindow(spec)
        self.assertAlmostEqual(sum(q.weights.values()), 1.0)
        for i in range(4):
            q.arrive(now=i)
        q.finish(0, True, now=0.05)
        q.finish(1, False, now=1.05)
        qos, t = q.compute(now=3.05)
        self.assertAlmostEqual(t["throughput"], 0.25)              # 1 ok of 4 arrived
        self.assertAlmostEqual(t["errors"], 0.5)
        # 2 done (1 within) + 1 overdue in flight (arrived at 2; the one at 3 is 50 ms old)
        self.assertAlmostEqual(t["latency"], 1 / 3)
        self.assertAlmostEqual(qos, 0.6 / 3 + 0.3 * 0.25 + 0.1 * 0.5)

    def test_graded(self):
        w = qoswindow.QosWindow({"kind": "graded", "slo_ms": 300, "tau_ms": 1000}, 30)
        for lat in (0.2, 0.3):                         # within the SLO: 1 each
            w.finish(w.arrive(100.0), True, 100.0 + lat)
        w.finish(w.arrive(101.0), True, 102.3)         # 1 s beyond the SLO: e^-1
        w.finish(w.arrive(102.0), False, 102.1)        # failed: 0
        q, terms = w.compute(103.0)
        self.assertAlmostEqual(q, (1 + 1 + math.exp(-1) + 0) / 4, places=6)

    def test_graded_falls_gradually(self):
        """A growing queue: each request waits 0.2 s more than the previous one."""
        w = qoswindow.QosWindow({"kind": "graded", "slo_ms": 300, "tau_ms": 1000}, 30)
        s = qoswindow.QosWindow({"kind": "simple", "slo_ms": 300}, 30)
        graded, simple = [], []
        for i in range(20):
            for win in (w, s):
                win.finish(win.arrive(100.0 + i), True, 100.0 + i + 0.2 * i)
            graded.append(w.compute(100.5 + i)[0])
            simple.append(s.compute(100.5 + i)[0])
        self.assertTrue(all(a >= b for a, b in zip(graded, graded[1:])))   # monotone
        steps = [round(a - b, 3) for a, b in zip(graded, graded[1:])]
        self.assertLess(max(steps), 0.2)                                    # no cliff
        self.assertGreater(graded[-1], simple[-1])

    def test_bad_spec(self):
        for spec in ({"kind": "x"}, {"kind": "composite", "terms": [{"metric": "cpu", "weight": 1}]},
                     {"kind": "simple", "slo_ms": 0}):
            with self.assertRaises((ValueError, KeyError)):
                qoswindow.QosWindow(spec)

    def test_offered_cores(self):
        o = qoswindow.OfferedCores(window_s=10, nominal_s=0.05)
        for i in range(20):
            o.arrive(now=i * 0.5)
        self.assertAlmostEqual(o.value(now=9.9), 2.0 * 0.05)       # 2 req/s x nominal
        for _ in range(5):
            o.cpu_used(0.1)
        self.assertAlmostEqual(o.value(now=9.9), 0.2)

    def test_copies_identical(self):
        self.assertTrue(filecmp.cmp(REPO / "apps/ubench/qoswindow.py", REPO / "apps/qos-app/qoswindow.py",
                                    shallow=False), "apps/*/qoswindow.py must be identical copies")


class TestUbench(unittest.TestCase):
    def setUp(self):
        self.s = scenario()

    def test_examples_valid(self):
        for f in sorted((REPO / "apps/ubench/examples").glob("*.yaml")):
            g = ubench.load_graph(str(f.relative_to(REPO)))
            self.assertIn(g["entry"], g["services"])
            qoswindow.parse_spec(g["qos"])

    def test_render_chain3(self):
        a = app("shop", "ubench", spec="apps/ubench/examples/chain-3.yaml")
        o = objs(ubench.render(a, self.s))
        self.assertEqual(o[0], {"apiVersion": "v1", "kind": "Namespace",
                                "metadata": {"name": "app-shop", "labels": {"app": "shop", "domain": "d1"}}})
        deps = by_kind(o, "Deployment")
        self.assertEqual(set(deps), {"gateway", "logic", "store"})
        self.assertEqual(set(by_kind(o, "Service")), {"gateway", "logic", "store"})
        self.assertEqual(node_of(deps["gateway"]), "edge-1")       # entry: first edge
        self.assertEqual(node_of(deps["logic"]), "edge-1")         # tier: edge in the graph
        self.assertEqual(node_of(deps["store"]), "fog-1")          # default: first fog
        for name, d in deps.items():
            self.assertEqual(d["metadata"]["namespace"], "app-shop")
            self.assertEqual(d["spec"]["template"]["metadata"]["labels"],
                             {"app": "shop", "component": name, "domain": "d1"})
            self.assertEqual(d["spec"]["selector"]["matchLabels"], {"app": "shop", "component": name})
            c = d["spec"]["template"]["spec"]["containers"][0]
            self.assertNotIn("resources", c)                         # no CPU limits
            env = env_of(d)
            self.assertEqual(env["SERVICE"], name)
            self.assertEqual(env["OTEL_RESOURCE_ATTRIBUTES"],
                             f"k8s.node.name=$(K8S_NODE_NAME),app=shop,domain=d1,component={name}")
            self.assertEqual(env["OTEL_EXPORTER_OTLP_ENDPOINT"], "http://$(K8S_NODE_IP):4317")
        self.assertEqual(deps["logic"]["spec"]["strategy"], {"type": "Recreate"})   # stateful
        self.assertNotIn("strategy", deps["gateway"]["spec"])
        graph = yaml.safe_load(by_kind(o, "ConfigMap")["ubench-graph"]["data"]["graph.yaml"])
        self.assertEqual(graph["qos"], {"kind": "simple", "slo_ms": 300})
        self.assertEqual(graph["services"]["logic"]["restore_ms_per_mib"], 10)   # defaults merged

    def test_placement_domain2_and_overrides(self):
        a = app("x", "ubench", domain="d2", spec="apps/ubench/examples/fanout.yaml")
        self.assertEqual(ubench.placement(a, self.s),
                         {"gateway": "edge-3", "worker-1": "fog-2", "worker-2": "fog-2", "worker-3": "fog-2"})

    def test_agent_conf(self):
        a = app("shop", "ubench", spec="apps/ubench/examples/chain-3.yaml")
        c = ubench.agent_conf(a, self.s)
        self.assertEqual(c["name"], "shop")
        self.assertEqual(list(c["components"]), ["gateway", "logic", "store"])
        logic = c["components"]["logic"]
        self.assertEqual(logic, {"deployment": "logic", "selector": "app=shop,component=logic", "migrable": True,
                                 "tiers": ["edge", "fog", "cloud"], "peers": ["gateway", "store"],
                                 "state_mib": 64.0, "cpu_s": 0.03, "priority": 1})
        self.assertFalse(c["components"]["gateway"]["migrable"])
        json.dumps(c)

    def test_metrics_conf(self):
        a = app("shop", "ubench", spec="apps/ubench/examples/chain-3.yaml")
        m = ubench.metrics_conf(a, self.s)
        self.assertEqual(m["app_qos"], {"query": 'avg(app_qos{app="shop"})', "type": "scalar"})
        self.assertIn("[5m:15s]", m["offered_cores"]["query"])
        self.assertIn('component="logic"', m["offered_cores"]["query"])
        self.assertIn('k8s_namespace_name="app-shop"', m["own_cpu_cores"]["query"])
        self.assertIn('k8s_pod_name=~"logic-[a-z0-9]+-[a-z0-9]+"', m["own_cpu_cores"]["query"])
        ref = json.loads((REPO / "agent/metrics-onco-a.conf").read_text())
        for k in ("node_cpu_cores", "link_rtt_ms"):
            self.assertEqual(m[k], ref[k])
        self.assertEqual(m["stage_s"]["node_label"], "component")

    def test_load_job(self):
        a = app("shop", "ubench", spec="apps/ubench/examples/chain-3.yaml",
                load={"profile": "ramp", "seed": 3, "scale": 0.5})
        o = objs(ubench.load_job(a, self.s, None, "run-1"))
        job = by_kind(o, "Job")["k6-load"]
        c = job["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(c["image"], common.K6_IMAGE)
        self.assertEqual(c["env"], [{"name": "TARGET_URL", "value": "http://gateway:8080/work"}])
        self.assertEqual(job["metadata"]["annotations"], {"macon/run-id": "run-1"})
        sched = json.loads(by_kind(o, "ConfigMap")["k6-load"]["data"]["schedule.json"])
        self.assertEqual(sched["seed"], 3)
        self.assertEqual(sched["time_unit"], "1m")
        self.assertEqual(sched["start_rate"], 150)                # 5 req/s x 0.5 x 60
        self.assertEqual(sched["peak_rate"], 13)                  # ceil(25 x 0.5)
        self.assertEqual(ubench.load_duration_s(a, self.s, None), 150)
        self.assertEqual(json.loads(objs(ubench.load_job(a, self.s, 7, None))[0]["data"]["schedule.json"])["seed"], 7)

    def test_bad_graphs(self):
        bad = [
            {"services": {}},
            {"services": {"a": {"calls": ["b"]}}},
            {"services": {"a": {"calls": ["b"]}, "b": {"calls": ["a"]}}},
            {"services": {"a": {"job": {"type": "gpu", "ms": 1}}}},
            {"services": {"a": {"job": {"type": "cpu"}}}},
            {"services": {"A_b": {}}},
            {"services": {"a": {}, "b": {}}},                       # b unreachable
            {"services": {"a": {"mode": "random"}}},
            {"services": {"a": {"tiers": ["moon"]}}},
            {"services": {"a": {"color": 1}}},
        ]
        for g in bad:
            with self.assertRaises(RenderError, msg=str(g)):
                ubench.validate_graph(g)

    def test_cloud_tier_without_cloud(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
            yaml.safe_dump({"services": {"a": {"calls": ["b"]}, "b": {"tier": "cloud"}}}, f)
            f.flush()
            a = app("x", "ubench", spec=f.name)
            self.assertEqual(ubench.placement(a, scenario(clouds=1))["b"], "cloud-1")
            with self.assertRaises(RenderError):
                ubench.placement(a, scenario(clouds=0))


class TestQosApp(unittest.TestCase):
    def test_render(self):
        a = app("q", "qos-app", domain="d2", qos={"kind": "simple", "slo_ms": 250})
        o = objs(qos_app.render(a, scenario()))
        dep = by_kind(o, "Deployment")["qos-app"]
        self.assertEqual(node_of(dep), "edge-3")
        env = env_of(dep)
        self.assertEqual(json.loads(env["QOS_SPEC"]), {"kind": "simple", "slo_ms": 250})
        self.assertIn("app=q,domain=d2,component=qos-app", env["OTEL_RESOURCE_ATTRIBUTES"])
        self.assertEqual(by_kind(o, "Service")["qos-app"]["spec"]["selector"], {"app": "q", "component": "qos-app"})
        c = qos_app.agent_conf(a, scenario())
        self.assertEqual(c["components"]["qos-app"]["selector"], "app=q,component=qos-app")
        m = qos_app.metrics_conf(a, scenario())
        self.assertIn('app_offered_cores{app="q",component="qos-app"}', m["offered_cores"]["query"])
        job = by_kind(objs(qos_app.load_job(a, scenario(), 1, "r")), "Job")["k6-load"]
        self.assertEqual(job["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"],
                         "http://qos-app:8080/work")


if __name__ == "__main__":
    unittest.main()
