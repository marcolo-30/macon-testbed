"""Node and link profiles in the scenario (python3 -m unittest discover -s macon/tests -t .)."""
import copy
import json
import unittest
from pathlib import Path

from macon import runner, scenario, topology
from macon.scenario import ScenarioError, resolve

REPO = Path(__file__).resolve().parents[2]

BASE = {
    "name": "t",
    "topology": {"fogs": {"fog-1": {"edges": 2}, "fog-2": {"edges": 2}}, "clouds": 1, "ram_budget_mb": 13000},
}


def sc(**topo):
    raw = copy.deepcopy(BASE)
    raw["topology"].update(topo)
    return resolve(raw, "x.yaml")


COUNTS = {"TF_VAR_fog_count": "2", "TF_VAR_edges_per_fog": "2", "TF_VAR_cloud_count": "1",
          "TF_VAR_ram_budget_mb": "13000"}


class Defaults(unittest.TestCase):
    def test_live_scenarios_keep_counts_only(self):
        for name in ("current-7", "ub-4arms"):
            with self.subTest(name=name):
                s = scenario.load(REPO / "scenarios" / f"{name}.yaml")
                self.assertTrue(topology.is_default(s))
                self.assertEqual(topology.tf_env(s), COUNTS)
                self.assertEqual(topology.extra_env(s), {})
                mv, counts_only = topology.make_vars(s)
                self.assertEqual(mv, {"FOG": "2", "EDGE_PER_FOG": "2", "CLOUD": "1", "RAM_BUDGET_MB": "13000"})
                self.assertTrue(counts_only)
                self.assertEqual(runner.cluster_command(s), (
                    ["make", "cluster-up", "FOG=2", "EDGE_PER_FOG=2", "CLOUD=1", "RAM_BUDGET_MB=13000"], {}))

    def test_overrides_equal_to_defaults_change_nothing(self):
        s = sc(tier_profiles={"edge": {"cpus": 1}}, link_profiles={"fog-fog": {"rtt_ms": 20}},
               nodes={"edge-2": {"memory_mb": 1024}})
        self.assertEqual(topology.tf_env(s), COUNTS)

    def test_verify_env_defaults_match_verify_table(self):
        s = scenario.load(REPO / "scenarios" / "current-7.yaml")
        env = topology.verify_env(s)
        self.assertEqual(json.loads(env["DESIGN_LINKS_JSON"]),
                         {"edge-fog-same": 10, "edge-fog-other": 30, "edge-edge-same": 20, "edge-edge-other": 40,
                          "fog-fog": 20, "cloud-fog": 40, "cloud-edge": 50, "cloud-cloud": 2})
        nodes = json.loads(env["DESIGN_NODES_JSON"])
        self.assertEqual(nodes["edge-3"], {"tier": "edge", "parent": "fog-2", "profile": "rpi", "cpus": 1,
                                           "memory_mb": 1024})


class Overrides(unittest.TestCase):
    def test_tier_profiles_partial_merge(self):
        s = sc(tier_profiles={"cloud": {"cpus": 6}})
        self.assertEqual(s["topology"]["tier_profiles"]["cloud"], {"profile": "vm", "cpus": 6, "memory_mb": 4096})
        env = topology.tf_env(s)
        self.assertEqual(json.loads(env["TF_VAR_tier_profiles"]),
                         dict(topology.tier_profiles(), cloud={"profile": "vm", "cpus": 6, "memory_mb": 4096}))
        self.assertNotIn("TF_VAR_workers", env)        # uniform: Terraform generates the workers
        self.assertNotIn("TF_VAR_link_profiles", env)
        self.assertEqual(s["nodes"][-1]["cpus"], 6)
        self.assertFalse(topology.make_vars(s)[1])

    def test_link_profiles_partial_merge_all_relations_filled(self):
        s = sc(link_profiles={"cloud-edge": {"rtt_ms": 80, "rate_mbit": 10}})
        env = topology.tf_env(s)
        lp = json.loads(env["TF_VAR_link_profiles"])
        self.assertEqual(set(lp), set(topology.LINK_KEYS))
        self.assertEqual(lp["cloud-edge"], {"rtt_ms": 80, "jitter_ms": 5, "loss_pct": 0.5, "rate_mbit": 10})
        self.assertEqual(set(env) - set(COUNTS), {"TF_VAR_link_profiles"})
        links = {(x["a"], x["b"]): x["rtt_ms"] for x in topology.links(s)}
        self.assertEqual(links[("edge-1", "cloud-1")], 80)
        self.assertEqual(json.loads(topology.verify_env(s)["DESIGN_LINKS_JSON"])["cloud-edge"], 80)

    def test_per_node_values_need_workers_list(self):
        s = sc(fogs={"fog-1": {"edges": 2, "cpus": 3, "memory_mb": 3072, "profile": "gateway-xl"},
                     "fog-2": {"edges": 2}},
               nodes={"edge-2": {"cpus": 2, "memory_mb": 2048, "profile": "rpi5"}}, ram_budget_mb=14336)
        self.assertEqual(topology.overrides(s), (False, False, ["edge-2", "fog-1"]))
        env = topology.tf_env(s)
        self.assertEqual(set(env) - set(COUNTS), {"TF_VAR_workers"})
        self.assertEqual(env["TF_VAR_edges_per_fog"], "2")
        self.assertEqual(env["TF_VAR_ram_budget_mb"], "14336")
        w = {x["name"]: x for x in json.loads(env["TF_VAR_workers"])}
        self.assertEqual(w["edge-2"], {"name": "edge-2", "tier": "edge", "profile": "rpi5", "cpus": 2,
                                       "memory": "2048m", "parent": "fog-1"})
        self.assertEqual(w["fog-1"]["memory"], "3072m")
        self.assertEqual(w["fog-2"]["cpus"], 2)
        self.assertEqual(topology.capacity_cores(s), {"rpi": 1, "rpi5": 2, "gateway-xl": 3, "gateway": 2, "vm": 4})
        argv, extra = runner.cluster_command(s)
        self.assertEqual(set(extra), {"TF_VAR_workers"})

    def test_per_node_ram_budget(self):
        # defaults: 4 x 1024 + 2 x 2048 + 4096 = 12288; edge-1 +700 MB -> 12988 fits, +713 does not
        sc(nodes={"edge-1": {"memory_mb": 1724}})
        with self.assertRaisesRegex(ScenarioError, "13001 MB, above ram_budget_mb \\(13000 MB\\)"):
            sc(nodes={"edge-1": {"memory_mb": 1737}})
        s = sc(nodes={"edge-1": {"memory_mb": 1724}})
        self.assertEqual(topology.ram_mb(s), 12988)

    def test_live_diff_sees_limits_and_profile(self):
        s = sc(nodes={"edge-2": {"cpus": 2, "profile": "rpi5"}})
        live = {f"k3d-continuum-agent-{i}": {"name": n["name"], "tier": n["tier"], "parent": n["parent"] or "",
                                             "profile": n["profile"], "cpus": n["cpus"], "memory_mb": n["memory_mb"]}
                for i, n in enumerate(s["nodes"])}
        self.assertEqual(topology.live_diff(s, live), [])
        live["k3d-continuum-agent-1"].update(cpus=1, profile="rpi")
        diffs = topology.live_diff(s, live)
        self.assertEqual(len(diffs), 2)
        self.assertIn("edge-2 cpus live 1 -> scenario 2", diffs[1])

    def test_hetero_example(self):
        s = scenario.load(REPO / "scenarios" / "hetero.yaml")
        self.assertEqual(set(topology.extra_env(s)), {"TF_VAR_tier_profiles", "TF_VAR_link_profiles", "TF_VAR_workers"})
        self.assertLessEqual(topology.ram_mb(s), s["topology"]["ram_budget_mb"])


class Validation(unittest.TestCase):
    def check(self, msg, **topo):
        with self.assertRaisesRegex(ScenarioError, msg):
            sc(**topo)

    def test_errors(self):
        self.check("topology.tier_profiles: unknown key\\(s\\) gpu", tier_profiles={"gpu": {"cpus": 1}})
        self.check("topology.tier_profiles.edge: unknown key\\(s\\) ram", tier_profiles={"edge": {"ram": 1}})
        self.check("topology.tier_profiles.edge.cpus: expected a positive number", tier_profiles={"edge": {"cpus": 0}})
        self.check("topology.tier_profiles.fog.memory_mb: expected an integer >= 64",
                   tier_profiles={"fog": {"memory_mb": "2g"}})
        self.check("topology.link_profiles: unknown key\\(s\\) edge-cloud", link_profiles={"edge-cloud": {"rtt_ms": 1}})
        self.check("topology.link_profiles.fog-fog: unknown key\\(s\\) delay", link_profiles={"fog-fog": {"delay": 1}})
        self.check("topology.link_profiles.fog-fog.loss_pct: expected a number between 0 and 100",
                   link_profiles={"fog-fog": {"loss_pct": 101}})
        self.check("topology.link_profiles.fog-fog.rtt_ms: expected a number", link_profiles={"fog-fog": {"rtt_ms": "x"}})
        self.check("topology.link_profiles.fog-fog.rate_mbit: expected a number >= 0",
                   link_profiles={"fog-fog": {"rate_mbit": -1}})
        self.check("topology.nodes: unknown node 'edge-9'", nodes={"edge-9": {"cpus": 2}})
        self.check("topology.nodes.edge-1: unknown key\\(s\\) edges", nodes={"edge-1": {"edges": 2}})
        self.check("topology.nodes.edge-1.profile: 'Big Pi' must match", nodes={"edge-1": {"profile": "Big Pi"}})
        self.check("topology.nodes: expected a mapping", nodes=["edge-1"])
        self.check("topology.fogs.fog-1: unknown key\\(s\\) ram", fogs={"fog-1": {"edges": 1, "ram": 1}})
        self.check("topology.nodes.fog-1: cpus also set in topology.fogs.fog-1",
                   fogs={"fog-1": {"edges": 1, "cpus": 3, "profile": "gw3"}}, nodes={"fog-1": {"cpus": 3}})

    def test_profile_means_one_cpu_quota(self):
        self.check("profile 'rpi' has 1 cpus on edge-1 but 2 on edge-2", nodes={"edge-2": {"cpus": 2}})


if __name__ == "__main__":
    unittest.main()
