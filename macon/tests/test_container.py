"""Unit tests of `type: container` (macon/apps/container.py) and the Python SDK
(apps/sdk/python/macon_app.py; runs without OpenTelemetry installed).

  python3 -m unittest discover -s macon/tests -t .
"""
import contextlib
import filecmp
import io
import json
import os
import sys
import time
import unittest
from unittest import mock

from macon import scenario as scenario_mod
from macon.apps import common, container
from macon.apps.common import RenderError
from macon.tests.test_apps import app, by_kind, env_of, node_of, objs, scenario

REPO = common.REPO
sys.path.insert(0, str(REPO / "apps" / "sdk" / "python"))
import macon_app  # noqa: E402

HELLO = "apps/examples/hello.yaml"
SHOP = {
    "components": {
        "web": {"image": "nginx@sha256:" + "0" * 64, "port": 80, "entry": True, "calls": ["api"],
                "env": {"MODE": "fast", "DEBUG": True, "N": 3}, "args": ["--x", 1]},
        "api": {"build": "apps/examples/hello", "migrable": True, "priority": 2, "tiers": ["fog", "cloud"],
                "state_mib": 16, "cpu_ms": 25, "calls": ["db"], "health": "/healthz",
                "resources": {"requests": {"memory": "64Mi"}}},
        "db": {"image": "postgres@sha256:" + "1" * 64, "port": 5432, "node": "cloud-1"},
    },
    "load": {"path": "/buy", "method": "post", "body": {"item": 1}},
}


def quiet(fn, *a, **k):
    """Call fn with the container plug-in's warnings (stderr) captured."""
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        return fn(*a, **k), err.getvalue()


class TestContainerRender(unittest.TestCase):
    def setUp(self):
        self.s = scenario()
        container._warned.clear()

    def test_hello_example(self):
        a = app("hello", "container", spec=HELLO)
        o = objs(container.render(a, self.s))
        deps, svcs = by_kind(o, "Deployment"), by_kind(o, "Service")
        self.assertEqual(set(deps), {"front", "back"})
        self.assertEqual(set(svcs), {"front", "back"})
        self.assertEqual(node_of(deps["front"]), "edge-1")
        self.assertEqual(node_of(deps["back"]), "edge-1")            # tier: edge
        c = deps["front"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual((c["image"], c["imagePullPolicy"]), ("hello:dev", "Never"))
        self.assertEqual(c["readinessProbe"]["httpGet"], {"path": "/health", "port": 8080})
        env = env_of(deps["front"])
        self.assertEqual(env["DOWNSTREAM_URL"], "http://back:8080/work")
        self.assertEqual(env["MACON_ENTRY"], "true")
        self.assertEqual(env_of(deps["back"])["MACON_ENTRY"], "false")
        self.assertEqual(json.loads(env["QOS_SPEC"]), {"kind": "simple", "slo_ms": 300})

    def test_render_shop(self):
        a = app("shop", "container", spec=SHOP, qos={"kind": "simple", "slo_ms": 250})
        o = objs(container.render(a, self.s))
        self.assertEqual(o[0]["kind"], "Namespace")
        self.assertEqual(o[0]["metadata"]["name"], "app-shop")
        deps, svcs = by_kind(o, "Deployment"), by_kind(o, "Service")
        self.assertEqual(list(deps), ["web", "api", "db"])
        self.assertEqual({n: node_of(d) for n, d in deps.items()},
                         {"web": "edge-1", "api": "fog-1", "db": "cloud-1"})
        for name, d in deps.items():
            self.assertEqual(d["metadata"]["namespace"], "app-shop")
            self.assertEqual(d["spec"]["template"]["metadata"]["labels"],
                             {"app": "shop", "component": name, "domain": "d1"})
            self.assertEqual(d["spec"]["selector"]["matchLabels"], {"app": "shop", "component": name})
            env = env_of(d)
            self.assertEqual(env["OTEL_EXPORTER_OTLP_ENDPOINT"], "http://$(K8S_NODE_IP):4317")
            self.assertEqual(env["OTEL_RESOURCE_ATTRIBUTES"],
                             f"k8s.node.name=$(K8S_NODE_NAME),app=shop,domain=d1,component={name}")
            self.assertEqual((env["MACON_APP"], env["MACON_COMPONENT"], env["MACON_DOMAIN"]),
                             ("shop", name, "d1"))
            self.assertEqual(json.loads(env["QOS_SPEC"]), {"kind": "simple", "slo_ms": 250})
            names = [e["name"] for e in d["spec"]["template"]["spec"]["containers"][0]["env"]]
            self.assertLess(names.index("K8S_NODE_IP"), names.index("OTEL_EXPORTER_OTLP_ENDPOINT"))
        web = deps["web"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(web["imagePullPolicy"], "IfNotPresent")
        self.assertEqual(web["args"], ["--x", "1"])
        self.assertEqual(web["readinessProbe"], {"tcpSocket": {"port": 80}, "periodSeconds": 2})
        self.assertNotIn("resources", web)
        self.assertEqual(env_of(deps["web"])["DEBUG"], "true")
        self.assertEqual(env_of(deps["web"])["MACON_ENTRY"], "true")
        api = deps["api"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual((api["image"], api["imagePullPolicy"]), ("hello:dev", "Never"))
        self.assertEqual(api["resources"], {"requests": {"memory": "64Mi"}})
        self.assertEqual(env_of(deps["api"])["MACON_CPU_S"], "0.025")
        self.assertEqual(deps["api"]["spec"]["strategy"], {"type": "Recreate"})   # state_mib > 0
        self.assertNotIn("strategy", deps["web"]["spec"])
        self.assertEqual(svcs["db"]["spec"]["ports"], [{"port": 5432, "targetPort": 5432}])
        self.assertEqual(svcs["api"]["spec"]["selector"], {"app": "shop", "component": "api"})

    def test_placement_domain2(self):
        a = app("shop", "container", domain="d2", spec=SHOP)
        self.assertEqual(container.placement(a, self.s), {"web": "edge-3", "api": "fog-2", "db": "cloud-1"})

    def test_agent_conf(self):
        c = container.agent_conf(app("shop", "container", spec=SHOP), self.s)
        self.assertEqual(c["name"], "shop")
        self.assertEqual(c["namespace"], "app-shop")
        self.assertEqual(c["components"]["api"], {
            "deployment": "api", "selector": "app=shop,component=api", "migrable": True,
            "tiers": ["fog", "cloud"], "peers": ["db", "web"], "state_mib": 16.0, "cpu_s": 0.025, "priority": 2})
        self.assertEqual(c["components"]["web"], {
            "deployment": "web", "selector": "app=shop,component=web", "migrable": False,
            "peers": ["api"], "state_mib": 0.0, "cpu_s": 0.0})
        json.dumps(c)

    def test_metrics_conf_matches_ubench(self):
        """The same metric names as ubench, so reactive / proactive work unchanged."""
        from macon.apps import ubench
        m = container.metrics_conf(app("shop", "container", spec=SHOP), self.s)
        u = ubench.metrics_conf(app("shop", "ubench", spec="apps/ubench/examples/chain-3.yaml"), self.s)
        self.assertEqual(set(m), set(u))
        self.assertEqual(m["app_qos"], {"query": 'avg(app_qos{app="shop"})', "type": "scalar"})
        self.assertIn("app_stage_duration_seconds_sum", m["stage_s"]["query"])
        self.assertIn('component="api"', m["offered_cores"]["query"])
        self.assertIn('k8s_pod_name=~"api-[a-z0-9]+-[a-z0-9]+"', m["own_cpu_cores"]["query"])
        for k in ("node_cpu_cores", "link_rtt_ms", "offered_cores_by_component", "own_cpu_cores_by_component"):
            self.assertEqual(m[k], u[k])

    def test_metrics_conf_without_migrable(self):
        spec = {"components": {"a": {"image": "x@sha256:" + "2" * 64}}}
        m, err = quiet(container.metrics_conf, app("x", "container", spec=spec), self.s)
        self.assertNotIn("offered_cores", m)
        self.assertIn("app_qos", m)
        self.assertIn("migrable", err)

    def test_load_job(self):
        a = app("shop", "container", spec=SHOP, load={"profile": "ramp", "seed": 3, "scale": 1.0})
        o = objs(container.load_job(a, self.s, None, "run-1"))
        job = by_kind(o, "Job")["k6-load"]
        c = job["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(c["image"], common.K6_IMAGE)
        self.assertEqual({e["name"]: e["value"] for e in c["env"]},
                         {"TARGET_URL": "http://web:80/buy", "METHOD": "POST", "SEND_CPU_MS": "0",
                          "BODY": '{"item":1}', "CONTENT_TYPE": "application/json"})
        self.assertEqual(job["metadata"]["annotations"], {"macon/run-id": "run-1"})
        self.assertEqual(job["metadata"]["namespace"], "app-shop")
        sched = json.loads(by_kind(o, "ConfigMap")["k6-load"]["data"]["schedule.json"])
        self.assertEqual(sched["seed"], 3)
        self.assertEqual(container.load_duration_s(a, self.s, None), 150)
        js = by_kind(o, "ConfigMap")["k6-load"]["data"]["load.js"]
        self.assertIn("__ENV.METHOD", js)

    def test_load_job_defaults(self):
        o = objs(container.load_job(app("hello", "container", spec=HELLO), self.s, 2, None))
        c = by_kind(o, "Job")["k6-load"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual({e["name"]: e["value"] for e in c["env"]},
                         {"TARGET_URL": "http://front:8080/work", "METHOD": "GET", "SEND_CPU_MS": "0"})

    def test_build_app(self):
        calls = []
        with mock.patch.object(common, "run", side_effect=calls.append):
            container.build_app(app("hello", "container", spec=HELLO), self.s)
        self.assertEqual(calls, [
            ["docker", "build", "-t", "hello:dev", "-f", str(REPO / "apps/examples/hello/Dockerfile"),
             str(REPO / "apps")],
            ["k3d", "image", "import", "hello:dev", "-c", common.CLUSTER]])        # once per image

    def test_unpinned_image_warns(self):
        spec = {"components": {"a": {"image": "nginx:latest", "migrable": True}}}
        _, err = quiet(container.load_spec, spec)
        self.assertIn("not pinned by digest", err)

    def test_bad_specs(self):
        img = "x@sha256:" + "3" * 64
        bad = [
            None,
            {"components": {}},
            {"components": {"a": {"image": img}}, "extra": 1},                     # unknown top key
            {"components": {"a": {"image": img, "colour": 1}}},                    # unknown key
            {"components": {"a": {}}},                                             # no image/build
            {"components": {"A_b": {"image": img}}},                               # bad name
            {"components": {"a": {"image": img}, "b": {"image": img}}},            # no entry
            {"components": {"a": {"image": img, "entry": True}, "b": {"image": img, "entry": True}}},
            {"components": {"a": {"image": img, "calls": ["z"]}}},                 # unknown callee
            {"components": {"a": {"image": img, "port": 0}}},
            {"components": {"a": {"image": img, "port": "80"}}},
            {"components": {"a": {"image": img, "tiers": ["moon"]}}},
            {"components": {"a": {"image": img, "tier": "moon"}}},
            {"components": {"a": {"image": img, "migrable": "yes"}}},
            {"components": {"a": {"image": img, "env": {"OTEL_EXPORTER_OTLP_ENDPOINT": "x"}}}},  # reserved
            {"components": {"a": {"image": img, "env": {"1X": "x"}}}},
            {"components": {"a": {"image": img, "env": {"X": {"a": 1}}}}},
            {"components": {"a": {"image": img, "state_mib": -1}}},
            {"components": {"a": {"image": img, "resources": {"cpu": 1}}}},
            {"components": {"a": {"image": img, "health": "health"}}},
            {"components": {"a": {"build": {"dir": "x"}}}},
            {"components": {"a": {"image": img}}, "load": {"path": "work"}},
            {"components": {"a": {"image": img}}, "load": {"method": "FETCH"}},
            {"components": {"a": {"image": img}}, "load": {"url": "/x"}},
        ]
        for spec in bad:
            with self.assertRaises(RenderError, msg=str(spec)):
                quiet(container.load_spec, spec)

    def test_missing_file(self):
        with self.assertRaises(RenderError):
            container.load_spec("apps/examples/nope.yaml")

    def test_cycles_allowed(self):
        """calls only give the agent's peers: a cycle is not an error."""
        img = "x@sha256:" + "4" * 64
        spec, _ = quiet(container.validate_spec, {"components": {
            "a": {"image": img, "entry": True, "calls": ["b"]}, "b": {"image": img, "calls": ["a"]}}})
        self.assertEqual(container.peers(spec, "a"), ["b"])

    def test_scenario_accepts_container(self):
        s = scenario_mod.load(str(REPO / "scenarios" / "byoa-hello.yaml"))
        a = s["apps"][0]
        self.assertEqual((a["type"], a["spec"]), ("container", HELLO))
        self.assertEqual(container.placement(a, s), {"front": "edge-1", "back": "edge-1"})


class TestSdk(unittest.TestCase):
    class Meter:
        """Records what the SDK reports (no OpenTelemetry needed)."""

        def __init__(self):
            self.points, self.gauges = [], {}

        def _inst(self, name):
            meter = self

            class Inst:
                def add(self, v, attrs=None):
                    meter.points.append((name, v, attrs or {}))

                def record(self, v, attrs=None):
                    meter.points.append((name, v, attrs or {}))
            return Inst()

        def create_counter(self, name, **_k):
            return self._inst(name)

        def create_histogram(self, name, **_k):
            return self._inst(name)

        def create_observable_gauge(self, name, callbacks, **_k):
            self.gauges[name] = callbacks[0]

        def values(self, name):
            return [p for p in self.points if p[0] == name]

    def make(self, env=None, **kw):
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith(("MACON_", "QOS_", "OTEL_EXPORTER_OTLP_ENDPOINT"))}
        clean.update(env or {})
        meter = self.Meter()
        with mock.patch.dict(os.environ, clean, clear=True):
            return macon_app.MaconApp(meter=meter, **kw), meter

    def test_qoswindow_copy_identical(self):
        self.assertTrue(filecmp.cmp(REPO / "apps/sdk/python/qoswindow.py", REPO / "apps/ubench/qoswindow.py",
                                    shallow=False), "apps/sdk/python/qoswindow.py must equal apps/ubench's")

    def test_entry_request_flow(self):
        m, meter = self.make(qos={"kind": "simple", "slo_ms": 1000})
        self.assertTrue(m.entry)
        for _ in range(3):
            with m.request():
                pass
        with m.request() as r:
            r.fail()
        with self.assertRaises(KeyError):
            with m.request():
                raise KeyError("boom")
        qos, terms = m.compute()
        self.assertAlmostEqual(qos, 3 / 5)
        self.assertEqual(terms, {"latency": 3 / 5})
        self.assertEqual(len(meter.values("app.arrivals")), 5)
        self.assertEqual([p[2]["status"] for p in meter.values("app.handled")], ["ok"] * 3 + ["error"] * 2)
        self.assertEqual(len(meter.values("app.e2e.duration")), 5)
        self.assertEqual(meter.gauges["app.qos"](None)[0].value, qos)
        self.assertEqual({o.attributes["term"] for o in meter.gauges["app.qos.term"](None)}, {"latency"})

    def test_waiting_excluded_from_stage(self):
        m, meter = self.make()
        with m.request() as r:
            with r.waiting():
                time.sleep(0.05)
        self.assertGreaterEqual(r.waited, 0.04)
        self.assertLess(meter.values("app.stage.duration")[0][1], 0.03)

    def test_env_wins_and_non_entry(self):
        m, meter = self.make({"MACON_APP": "shop", "MACON_COMPONENT": "api", "MACON_ENTRY": "false",
                              "MACON_CPU_S": "0.02", "QOS_SPEC": '{"kind":"simple","slo_ms":100}',
                              "QOS_WINDOW_S": "10"}, app="other", component="x", entry=True)
        self.assertEqual((m.app, m.component, m.entry), ("shop", "api", False))
        self.assertEqual(m.qos_spec, {"kind": "simple", "slo_ms": 100})
        self.assertNotIn("app.qos", meter.gauges)
        with m.request(measure_cpu=False):
            pass
        self.assertEqual(meter.values("app.arrivals"), [])
        self.assertAlmostEqual(m.offered.value(), 1 / 10 * 0.02)       # nominal CPU, 1 arrival in 10 s
        self.assertAlmostEqual(meter.gauges["app.offered.cores"](None)[0].value, 0.002)
        self.assertEqual(m.compute(), (1.0, {}))

    def test_measured_cpu(self):
        m, _ = self.make()
        with m.request() as r:
            end = time.thread_time() + 0.02
            while time.thread_time() < end:
                pass
        self.assertGreaterEqual(r.cpu_s, 0.015)
        with m.request() as r2:
            r2.cpu(0.5)
        self.assertEqual(r2.cpu_s, 0.5)

    def test_track_decorator(self):
        m, meter = self.make()

        @m.track
        def work(x):
            return x * 2

        async def acoro():
            return 7

        awork = m.track(acoro)
        import asyncio
        self.assertEqual(work(4), 8)
        self.assertEqual(asyncio.run(awork()), 7)
        self.assertEqual(len(meter.values("app.arrivals")), 2)

    def test_bad_qos(self):
        with self.assertRaises(ValueError):
            self.make(qos={"kind": "fancy"})

    def test_noop_without_endpoint(self):
        """No OTEL_EXPORTER_OTLP_ENDPOINT: nothing is exported, requests still work."""
        with mock.patch.dict(os.environ, {}, clear=True):
            m = macon_app.MaconApp()
        with m.request():
            pass
        self.assertEqual(m.compute()[0], 1.0)


if __name__ == "__main__":
    unittest.main()
