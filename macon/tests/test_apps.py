"""Unit tests of the application renderers (macon/apps) and the shared QoS window.

  python3 -m unittest discover -s macon/tests -t .
"""
import filecmp
import json
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from macon.apps import common, onco, qos_app, ubench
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
                                 "state_mib": 64.0})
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


class TestOnco(unittest.TestCase):
    def test_placement(self):
        a = app("onco", "onco", qos={"kind": "simple", "slo_ms": 30000})
        self.assertEqual(onco.placement(a, scenario())["archive"], "cloud-1")
        p = onco.placement(a, scenario(clouds=0))
        self.assertEqual(p["archive"], "fog-1")                    # no cloud: the domain's fog
        self.assertEqual((p["ingest"], p["scanner"], p["analysis"]), ("edge-1", "edge-1", "fog-1"))
        b = app("o2", "onco", domain="d2", params={"placement": {"analysis": "cloud-1"}})
        p = onco.placement(b, scenario())
        self.assertEqual((p["ingest"], p["broker"], p["analysis"]), ("edge-3", "fog-2", "cloud-1"))

    def test_render(self):
        a = app("onco", "onco", qos={"kind": "composite", "terms": [
            {"metric": "latency", "slo_ms": 20000, "weight": 0.5}, {"metric": "throughput", "weight": 0.5}]},
            params={"analysis_cpu_s": 2})
        o = objs(onco.render(a, scenario(clouds=0)))
        deps = by_kind(o, "Deployment")
        self.assertEqual(set(deps), {f"onco-{c}" for c in onco.COMPONENTS})
        self.assertEqual(node_of(deps["onco-archive"]), "fog-1")
        self.assertEqual(deps["onco-analysis"]["spec"]["strategy"], {"type": "Recreate"})
        self.assertEqual(env_of(deps["onco-analysis"])["ANALYSIS_CPU_S"], "2")
        self.assertEqual(env_of(deps["onco-triage"])["SLO_S"], "20")
        self.assertEqual(env_of(deps["onco-triage"])["OTEL_RESOURCE_ATTRIBUTES"],
                         "k8s.node.name=$(K8S_NODE_NAME),app=onco,domain=d1")
        self.assertEqual(set(by_kind(o, "Service")), {"onco-broker", "onco-archive"})

    def test_conf_and_load(self):
        a = app("onco", "onco", load={"profile": "onoff-long", "seed": 2, "scale": 0.5},
                params={"rate_scale": 2})
        c = onco.agent_conf(a, scenario())
        self.assertEqual(list(c["components"])[0], "analysis")
        self.assertEqual(c["components"]["analysis"]["selector"], "app=onco,component=analysis")
        m = onco.metrics_conf(a, scenario())
        self.assertIn('app="onco"', m["offered_cores"]["query"])
        self.assertIn("onco-analysis-", m["own_cpu_cores"]["query"])
        o = objs(onco.load_job(a, scenario(), None, None))
        job = by_kind(o, "Job")["onco-scanner"]
        env = {e["name"]: e.get("value") for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertEqual((env["SEED"], env["RATE_SCALE"]), ("2", "1"))
        self.assertEqual(job["spec"]["template"]["spec"]["nodeSelector"], {"continuum/name": "edge-1"})


if __name__ == "__main__":
    unittest.main()
