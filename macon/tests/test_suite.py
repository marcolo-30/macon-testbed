"""macon suite: the suite file, the generated scenarios and the checks (no cluster)."""
import csv
import importlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from macon import runner, suite
from macon.scenario import load as load_scenario

importlib.import_module("macon.agents")      # the real module: runner.arm_policy reads it
REPO = Path(__file__).resolve().parents[2]
TEMPLATE = REPO / "scenarios" / "templates" / "paper-suite.yaml"


def raw(**over):
    r = yaml.safe_load(TEMPLATE.read_text())
    r.update(over)
    return r



def setUpModule():
    # the image pre-pull talks to Docker (macon/prepull.py): not in unit tests
    p = mock.patch("macon.prepull.prepull", return_value=[])
    p.start()
    unittest.addModuleCleanup(p.stop)

class Env:
    """A temporary workspace and results directory."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "ws").mkdir()
        (root / "res").mkdir()
        self.ws, self.res = root / "ws", root / "res"
        self.patch = mock.patch.dict(os.environ, {"MACON_HOME": str(self.ws), "MACON_RESULTS_DIR": str(self.res)})
        self.patch.start()
        return self

    def __exit__(self, *a):
        self.patch.stop()
        self.tmp.cleanup()

    def report(self, name, rows):
        d = self.res / f"{name}-report"
        d.mkdir(parents=True, exist_ok=True)
        keys = ["arm", "seed", "valid", "qos_mean", "t_qos_lt_0_8", "cost_units", "migrations"]
        with open(d / "runs.csv", "w", newline="") as f:
            w = csv.DictWriter(f, keys)
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, "") for k in keys})

    def run_dir(self, name, arm, seed, events=(), status="ok"):
        d = self.res / f"{name}-{arm}-s{seed}"
        (d / "agent-d1").mkdir(parents=True, exist_ok=True)
        (d / "manifest.json").write_text(json.dumps({"status": status}))
        (d / "agent-d1" / "events.jsonl").write_text("".join(json.dumps({"kind": k}) + "\n" for k in events))


def row(arm, seed, q, t_low=200, cost=1000, valid=True):
    return {"arm": arm, "seed": seed, "valid": str(valid), "qos_mean": q, "t_qos_lt_0_8": t_low,
            "cost_units": cost, "migrations": 0 if arm == "none" else 6}


class SuiteFile(unittest.TestCase):
    def test_template_is_valid(self):
        s = suite.validate(raw())
        self.assertEqual(s["steps"], ["smoke", "data", "train", "four-arms", "ablation", "hetero"])
        self.assertEqual((s["app"]["name"], s["app"]["type"]), ("chain", "ubench"))   # the reference app

    def test_errors_are_explicit(self):
        cases = {"app.spec is required": raw(app={"name": "x", "qos": {}, "load": {"profile": "ramp"}}),
                 "unknown keys": raw(color="red"),
                 "seeds": raw(seeds=0),
                 "steps": raw(steps=["smoke", "dance"]),
                 "need the model": raw(steps=["four-arms"]),
                 "app.name": raw(app=dict(raw()["app"], name="My App"))}
        for msg, r in cases.items():
            with self.subTest(msg), self.assertRaisesRegex(suite.SuiteError, msg):
                suite.validate(r)

    def test_steps_keep_the_suite_order(self):
        s = suite.validate(raw(steps=["hetero", "smoke"]))
        self.assertEqual(s["steps"], ["smoke", "hetero"])


class Scenarios(unittest.TestCase):
    def test_generated_scenarios_are_valid_and_paired(self):
        with Env() as env:
            s = suite.validate(raw(steps=list(suite.STEPS)), env.ws / "paper-suite.yaml")
            files = suite.write(s)
            self.assertEqual(sorted(files), sorted(set(suite.STEPS) - {"train"}))
            sc = {k: load_scenario(p) for k, p in files.items()}
            self.assertEqual(sc["four-arms"]["arms"], ["none", "cloud", "reactive", "proactive"])
            self.assertEqual(sc["four-arms"]["seeds"], list(range(1, 11)))
            self.assertEqual(sc["data"]["seeds"], list(range(101, 111)))   # never the evaluation seeds
            self.assertEqual(sc["ablation"]["arms"][-2:], ["proactive", "proactive-isolated"])
            self.assertEqual([a["name"] for a in sc["ablation"]["apps"]], ["chain", "chain-b"])
            self.assertEqual({a["domain"] for a in sc["ablation"]["apps"]}, {"d1"})
            self.assertEqual(len(sc["scale"]["domains"]), 3)
            model = sc["four-arms"]["agents"]["arm_params"]["proactive"]["model"]
            self.assertEqual(model, "models/tree-chain-h30.pkl")

    def test_second_instance_starts_on_edge_2(self):
        # µBench spec (services): gateway (entry) and logic (tier edge) move, store stays on the fog
        with Env() as env:
            s = suite.validate(raw(), env.ws / "paper-suite.yaml")
            spec = yaml.safe_load((env.ws / suite.placed_spec(s, "edge-2")).read_text())
            nodes = {n: c.get("node") for n, c in spec["services"].items()}
            self.assertEqual(nodes, {"gateway": "edge-2", "logic": "edge-2", "store": None})
            self.assertNotIn("tier", spec["services"]["logic"])

    def test_second_instance_of_a_container_app(self):
        with Env() as env:
            app = {"name": "hello", "type": "container", "spec": "apps/examples/hello.yaml",
                   "qos": {"kind": "simple", "slo_ms": 300}, "load": {"profile": "ramp-burst"}}
            s = suite.validate(raw(app=app), env.ws / "paper-suite.yaml")
            spec = yaml.safe_load((env.ws / suite.placed_spec(s, "edge-2")).read_text())
            self.assertEqual({c.get("node") for c in spec["components"].values()}, {"edge-2"})
            files = suite.write(s)                     # and the scenarios load with the copy
            self.assertEqual(load_scenario(files["ablation"])["apps"][1]["name"], "hello-b")


class Checks(unittest.TestCase):
    def suite(self, env):
        return suite.validate(raw(seeds=5), env.ws / "paper-suite.yaml")

    def test_a_load_that_does_not_stress_the_app_fails(self):
        with Env() as env:
            env.report("paper-smoke", [row("none", 1, 0.99, t_low=0), row("reactive", 1, 0.99, t_low=0)])
            env.run_dir("paper-smoke", "reactive", 1, ["agent_started"])
            checks = suite.check(self.suite(env), "smoke")
            fails = [c[1] for c in checks if c[0] == suite.FAIL]
            self.assertTrue(any("does not stress the app" in f for f in fails))
            self.assertTrue(any("never migrated" in f for f in fails))

    def test_four_arms_as_expected(self):
        with Env() as env:
            rs = []
            for s in range(1, 6):
                rs += [row("none", s, 0.58), row("cloud", s, 0.99, 0, 1800), row("reactive", s, 0.86, 150, 1000),
                       row("proactive", s, 0.95, 40, 1100)]
                for arm in ("reactive", "proactive"):
                    env.run_dir("paper-four-arms", arm, s, ["agent_started", "migration_done"])
            env.report("paper-four-arms", rs)
            checks = suite.check(self.suite(env), "four-arms")
            self.assertEqual([c for c in checks if c[0] != suite.PASS], [])

    def test_a_stalled_seed_drops_from_every_arm(self):
        with Env() as env:
            rs = [row("none", s, 0.58) for s in range(1, 6)]
            rs += [row("reactive", s, 0.86, valid=(s != 3)) for s in range(1, 6)]
            env.report("paper-hetero", rs)
            self.assertEqual(sorted(r["seed"] for r in suite.valid(suite.rows("paper-hetero"))
                                    if r["arm"] == "none"), [1, 2, 4, 5])

    def test_too_many_stalls_fail(self):
        with Env() as env:
            rs = [row("none", s, 0.58, valid=(s > 2)) for s in range(1, 6)]
            rs += [row("reactive", s, 0.86) for s in range(1, 6)]
            env.report("paper-hetero", rs)
            checks = suite.check(self.suite(env), "hetero")
            self.assertTrue(any(c[0] == suite.FAIL and "valid" in c[1] for c in checks))

    def test_ablation_without_contract_net_fails(self):
        with Env() as env:
            rs = []
            for s in range(1, 6):
                for arm in ("none", "reactive", "reactive-isolated", "reactive-central", "proactive",
                            "proactive-isolated"):
                    rs.append(row(arm, s, 0.6 if arm == "none" else 0.8))
                    if arm != "none":
                        env.run_dir("paper-ablation", arm, s, ["agent_started", "migration_done"])
            env.report("paper-ablation", rs)
            checks = suite.check(self.suite(env), "ablation")
            self.assertTrue(any(c[0] == suite.FAIL and "never asked for help" in c[1] for c in checks))

    def test_finished_step_needs_every_run_and_the_report(self):
        with Env() as env:
            s = self.suite(env)
            env.report("paper-hetero", [row("none", 1, 0.5)])
            self.assertFalse(suite.finished_step(s, "hetero"))
            for seed in range(1, 6):
                for arm in ("none", "reactive"):
                    env.run_dir("paper-hetero", arm, seed)
            self.assertTrue(suite.finished_step(s, "hetero"))


class Resume(unittest.TestCase):
    def test_resume_skips_finished_runs_and_redoes_interrupted_ones(self):
        from macon.tests.test_runner import FakeKube, fake_agents, fake_app
        from macon import plugins
        import sys
        sc = load_scenario(REPO / "scenarios" / "example.yaml")
        sc["seeds"] = [1, 2]
        live = {f"k3d-continuum-agent-{i}": {"name": n["name"], "tier": n["tier"], "parent": n["parent"] or ""}
                for i, n in enumerate(sc["nodes"])}
        kube = FakeKube(live)
        mods = {"macon.apps.ubench": fake_app(), "macon.agents": fake_agents()}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, mods), \
                mock.patch.dict(os.environ, {"MACON_RESULTS_DIR": tmp}), \
                mock.patch.object(runner, "Kube", lambda dry_run, log: kube), \
                mock.patch.object(runner, "_git", lambda: {"sha": "abc", "dirty": False}):
            plugins._warned.clear()
            done = Path(tmp) / "example-none-s1"
            done.mkdir()
            (done / "manifest.json").write_text(json.dumps({"status": "ok"}))
            half = Path(tmp) / "example-reactive-s2"
            half.mkdir()
            (half / "manifest.json").write_text(json.dumps({"status": "running"}))
            with self.assertRaisesRegex(RuntimeError, "--resume"):
                runner.run(sc, post_s=0, settle_s=0, log=lambda *a: None)
            res = runner.run(sc, post_s=0, settle_s=0, log=lambda *a: None, resume=True)
            self.assertEqual(sorted(m["run_id"] for m in res),
                             ["example-none-s2", "example-reactive-s1", "example-reactive-s2"])
            self.assertEqual(len([p for p in os.listdir(tmp) if ".interrupted-" in p]), 1)


if __name__ == "__main__":
    unittest.main()
