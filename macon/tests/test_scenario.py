"""Scenario validation, node naming, domains and RAM (python3 -m unittest discover -s macon/tests -t .)."""
import copy
import unittest
from pathlib import Path

from macon import scenario, topology
from macon.scenario import ScenarioError, resolve

REPO = Path(__file__).resolve().parents[2]

BASE = {
    "name": "t",
    "topology": {"fogs": {"fog-1": {"edges": 2}, "fog-2": {"edges": 1}}, "clouds": 1},
    "apps": [{"name": "a1", "type": "ubench", "domain": "d1", "qos": {"kind": "simple", "slo_ms": 300}}],
}


def sc(**over):
    raw = copy.deepcopy(BASE)
    raw.update(over)
    return resolve(raw, "x.yaml")


def topo(fogs, clouds=1, **kw):
    t = {"fogs": {f: {"edges": e} for f, e in fogs.items()}, "clouds": clouds}
    t.update(kw)
    return t


class Naming(unittest.TestCase):
    def test_edges_numbered_across_fogs_then_fogs_then_clouds(self):
        s = sc()
        self.assertEqual([(n["name"], n["tier"], n["parent"]) for n in s["nodes"]], [
            ("edge-1", "edge", "fog-1"), ("edge-2", "edge", "fog-1"), ("edge-3", "edge", "fog-2"),
            ("fog-1", "fog", None), ("fog-2", "fog", None), ("cloud-1", "cloud", None)])
        self.assertEqual(s["clouds"], ["cloud-1"])

    def test_fog_order_in_file_does_not_matter(self):
        s = sc(topology={"fogs": {"fog-2": {"edges": 1}, "fog-1": {"edges": 2}}, "clouds": 0})
        self.assertEqual([n["name"] for n in s["nodes"] if n["parent"] == "fog-2"], ["edge-3"])

    def test_fog_with_no_edges(self):
        s = sc(topology=topo({"fog-1": 2, "fog-2": 0}, clouds=0))
        self.assertEqual([n["name"] for n in s["nodes"]], ["edge-1", "edge-2", "fog-1", "fog-2"])

    def test_resolved_shape(self):
        s = sc()
        self.assertEqual(set(s), {"name", "topology", "infra", "images", "nodes", "domains", "clouds", "apps", "agents",
                                  "arms", "seeds", "path"})
        a = s["apps"][0]
        self.assertEqual(set(a), {"name", "type", "domain", "namespace", "spec", "qos", "load", "params"})
        self.assertEqual(a["namespace"], "app-a1")
        self.assertEqual(a["load"], {"profile": "ramp", "seed": 1, "scale": 1.0})
        self.assertEqual(s["agents"], {"policy": "passive", "params": {}, "cloud_agent": True})
        self.assertEqual(s["topology"], {"ram_budget_mb": 13000, "tier_profiles": topology.tier_profiles(),
                                         "link_profiles": topology.link_profiles()})
        self.assertEqual({k: s["nodes"][0][k] for k in ("profile", "cpus", "memory_mb")},
                         {"profile": "rpi", "cpus": 1, "memory_mb": 1024})


class Domains(unittest.TestCase):
    def test_default_one_domain_per_fog(self):
        s = sc()
        self.assertEqual(s["domains"], {"d1": {"fogs": ["fog-1"], "nodes": ["fog-1", "edge-1", "edge-2"]},
                                        "d2": {"fogs": ["fog-2"], "nodes": ["fog-2", "edge-3"]}})
        self.assertEqual({n["name"]: n["domain"] for n in s["nodes"]},
                         {"edge-1": "d1", "edge-2": "d1", "edge-3": "d2", "fog-1": "d1", "fog-2": "d2",
                          "cloud-1": None})

    def test_two_fogs_one_domain(self):
        s = sc(domains={"d1": {"fogs": ["fog-1", "fog-2"]}})
        self.assertEqual(list(s["domains"]), ["d1"])
        self.assertEqual(s["domains"]["d1"]["nodes"], ["fog-1", "edge-1", "edge-2", "fog-2", "edge-3"])

    def test_unlisted_fog_gets_its_own_domain(self):
        s = sc(domains={"east": {"fogs": ["fog-1"]}},
               apps=[{"name": "a1", "type": "ubench", "domain": "d2", "qos": {"kind": "simple", "slo_ms": 1}}])
        self.assertEqual(list(s["domains"]), ["east", "d2"])

    def test_fog_in_two_domains(self):
        with self.assertRaisesRegex(ScenarioError, "at most one domain"):
            sc(domains={"d1": {"fogs": ["fog-1"]}, "d2": {"fogs": ["fog-1", "fog-2"]}})

    def test_unknown_fog_in_domain(self):
        with self.assertRaisesRegex(ScenarioError, "unknown fog 'fog-9'"):
            sc(domains={"d1": {"fogs": ["fog-9"]}})

    def test_default_name_taken(self):
        with self.assertRaisesRegex(ScenarioError, "default domain name 'd2' is taken"):
            sc(domains={"d2": {"fogs": ["fog-1"]}})

    def test_app_domain_must_exist(self):
        with self.assertRaisesRegex(ScenarioError, "unknown domain 'd7'"):
            sc(apps=[{"name": "a1", "type": "ubench", "domain": "d7", "qos": {"kind": "simple", "slo_ms": 1}}])


class Validation(unittest.TestCase):
    def test_worker_count_bounds(self):
        with self.assertRaisesRegex(ScenarioError, "between 2 and 16"):
            sc(topology=topo({"fog-1": 0}, clouds=0))
        with self.assertRaisesRegex(ScenarioError, "between 2 and 16"):
            sc(topology=topo({"fog-1": 15}, clouds=1, ram_budget_mb=100000))

    def test_ram_budget(self):
        # 3 edges + 2 fogs + 1 cloud = 3*1024 + 2*2048 + 4096 = 11264 MB
        self.assertEqual(topology.ram_mb(sc()), 11264)
        sc(topology=topo({"fog-1": 2, "fog-2": 1}, ram_budget_mb=11264))
        with self.assertRaisesRegex(ScenarioError, "11264 MB, above ram_budget_mb \\(11263 MB\\)"):
            sc(topology=topo({"fog-1": 2, "fog-2": 1}, ram_budget_mb=11263))

    def test_fog_names(self):
        with self.assertRaisesRegex(ScenarioError, "fog-1, fog-2"):
            sc(topology={"fogs": {"gw": {"edges": 1}}, "clouds": 1})
        with self.assertRaisesRegex(ScenarioError, "without gaps"):
            sc(topology=topo({"fog-1": 1, "fog-3": 1}))

    def test_names(self):
        for bad in ("Bad", "a_b", "-a", ""):
            with self.assertRaises(ScenarioError):
                sc(name=bad)

    def test_unknown_keys_are_rejected(self):
        with self.assertRaisesRegex(ScenarioError, "unknown key\\(s\\) topolgy"):
            raw = copy.deepcopy(BASE)
            raw["topolgy"] = {}
            resolve(raw, "x.yaml")

    def test_duplicate_app(self):
        a = {"name": "a1", "type": "ubench", "domain": "d1", "qos": {"kind": "simple", "slo_ms": 1}}
        with self.assertRaisesRegex(ScenarioError, "duplicate app name"):
            sc(apps=[a, dict(a)])

    def test_agents_per_app(self):
        s = sc(agents={"per_app": {"a1": {"priority": 1, "params": {"qos_min": 0.9}}}})
        self.assertEqual(s["agents"]["per_app"], {"a1": {"priority": 1, "params": {"qos_min": 0.9}}})
        with self.assertRaisesRegex(ScenarioError, "agents.per_app.zz: unknown app"):
            sc(agents={"per_app": {"zz": {"priority": 1}}})
        with self.assertRaisesRegex(ScenarioError, "agents.per_app.a1.priority"):
            sc(agents={"per_app": {"a1": {"priority": "high"}}})
        with self.assertRaisesRegex(ScenarioError, "unknown key"):
            sc(agents={"per_app": {"a1": {"weight": 2}}})

    def test_app_type(self):
        with self.assertRaisesRegex(ScenarioError, "ubench, qos-app"):
            sc(apps=[{"name": "a1", "type": "web", "domain": "d1", "qos": {"kind": "simple", "slo_ms": 1}}])

    def test_load_profile_must_exist(self):
        with self.assertRaisesRegex(ScenarioError, "nope.json not found"):
            sc(apps=[{"name": "a1", "type": "ubench", "domain": "d1", "qos": {"kind": "simple", "slo_ms": 1},
                      "load": {"profile": "nope"}}])

    def test_composite_weights_normalised(self):
        s = sc(apps=[{"name": "a1", "type": "ubench", "domain": "d1", "qos": {"kind": "composite", "terms": [
            {"metric": "latency", "slo_ms": 300, "weight": 3}, {"metric": "errors", "weight": 1}]}}])
        self.assertEqual([t["weight"] for t in s["apps"][0]["qos"]["terms"]], [0.75, 0.25])

    def test_composite_latency_needs_slo(self):
        with self.assertRaisesRegex(ScenarioError, "needs slo_ms"):
            sc(apps=[{"name": "a1", "type": "ubench", "domain": "d1",
                      "qos": {"kind": "composite", "terms": [{"metric": "latency", "weight": 1}]}}])

    def test_arms(self):
        self.assertEqual(sc(arms=["none", "cloud", "reactive", "proactive", "passive"])["arms"],
                         ["none", "cloud", "reactive", "proactive", "passive"])
        with self.assertRaisesRegex(ScenarioError, "unknown arm"):
            sc(arms=["nope"])
        with self.assertRaisesRegex(ScenarioError, "needs a cloud node"):
            sc(arms=["cloud"], topology=topo({"fog-1": 1, "fog-2": 1}, clouds=0))
        s = sc(agents={"policy": "reactive", "arm_params": {"proactive": {"model": "m.pkl"}}})
        self.assertEqual(s["agents"]["arm_params"], {"proactive": {"model": "m.pkl"}})

    def test_isolated_arms(self):
        self.assertEqual(sc(arms=["none", "reactive", "reactive-isolated", "proactive-isolated"])["arms"],
                         ["none", "reactive", "reactive-isolated", "proactive-isolated"])
        with self.assertRaisesRegex(ScenarioError, "runs no agents"):
            sc(arms=["none-isolated"])
        with self.assertRaisesRegex(ScenarioError, "unknown arm 'nope-isolated'"):
            sc(arms=["nope-isolated"])
        self.assertEqual(sc(arms=["reactive-central"])["arms"], ["reactive-central"])
        with self.assertRaisesRegex(ScenarioError, "runs no agents"):
            sc(arms=["cloud-central"])
        q = {"kind": "simple", "slo_ms": 300}
        two = [{"name": "a1", "type": "ubench", "domain": "d1", "qos": q},
               {"name": "a2", "type": "ubench", "domain": "d2", "qos": q}]
        with self.assertRaisesRegex(ScenarioError, "needs every app in one domain"):
            sc(arms=["reactive-central"], apps=two)

    def test_policy_must_exist(self):
        with self.assertRaisesRegex(ScenarioError, "agent/policies/nope.py not found"):
            sc(agents={"policy": "nope"})
        sc(agents={"policy": "reactive"})

    def test_arms_and_seeds(self):
        with self.assertRaisesRegex(ScenarioError, "unknown arm"):
            sc(arms=["v0.9-policy"])
        with self.assertRaisesRegex(ScenarioError, "integer"):
            sc(seeds=["one"])


class Files(unittest.TestCase):
    def test_bundled_scenarios_are_valid(self):
        for f in sorted((REPO / "scenarios").glob("*.yaml")):
            with self.subTest(f=f.name):
                scenario.load(f)

    def test_missing_file(self):
        with self.assertRaisesRegex(ScenarioError, "cannot read"):
            scenario.load("/nonexistent/s.yaml")


class Terraform(unittest.TestCase):
    def test_uniform_topology_uses_counts_only(self):
        s = scenario.load(REPO / "scenarios" / "current-7.yaml")
        self.assertEqual(topology.tf_env(s), {"TF_VAR_fog_count": "2", "TF_VAR_edges_per_fog": "2",
                                              "TF_VAR_cloud_count": "1", "TF_VAR_ram_budget_mb": "13000"})

    def test_uneven_topology_adds_workers(self):
        s = scenario.load(REPO / "scenarios" / "uneven.yaml")
        env = topology.tf_env(s)
        self.assertIn("TF_VAR_workers", env)
        w = topology.workers(s)
        self.assertEqual([x["name"] for x in w], ["edge-1", "edge-2", "edge-3", "fog-1", "fog-2", "cloud-1"])
        self.assertEqual(w[2], {"name": "edge-3", "tier": "edge", "profile": "rpi", "cpus": 1,
                                "memory": "1024m", "parent": "fog-2"})
        self.assertEqual(w[3]["parent"], "")

    def test_links_and_relations(self):
        s = sc()
        links = {(x["a"], x["b"]): (x["relation"], x["rtt_ms"]) for x in topology.links(s)}
        self.assertEqual(len(links), 15)
        self.assertEqual(links[("edge-1", "fog-1")], ("edge-fog-same", 10))
        self.assertEqual(links[("edge-3", "fog-1")], ("edge-fog-other", 30))
        self.assertEqual(links[("edge-1", "edge-2")], ("edge-edge-same", 20))
        self.assertEqual(links[("edge-2", "edge-3")], ("edge-edge-other", 40))
        self.assertEqual(links[("fog-1", "fog-2")], ("fog-fog", 20))
        self.assertEqual(links[("fog-1", "cloud-1")], ("cloud-fog", 40))
        self.assertEqual(links[("edge-1", "cloud-1")], ("cloud-edge", 50))

    def test_live_diff(self):
        s = scenario.load(REPO / "scenarios" / "current-7.yaml")
        live = {f"k3d-continuum-agent-{i}": {"name": n["name"], "tier": n["tier"], "parent": n["parent"] or ""}
                for i, n in enumerate(s["nodes"])}
        self.assertEqual(topology.live_diff(s, live), [])
        del live["k3d-continuum-agent-6"]
        self.assertEqual(len(topology.live_diff(s, live)), 1)


if __name__ == "__main__":
    unittest.main()
