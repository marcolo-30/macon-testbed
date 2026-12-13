"""Run loop with fake plug-ins and a fake kubectl (no cluster needed)."""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from macon import plugins, runner, scenario

REPO = Path(__file__).resolve().parents[2]



def setUpModule():
    # the image pre-pull talks to Docker (macon/prepull.py): not in unit tests
    p = mock.patch("macon.prepull.prepull", return_value=[])
    p.start()
    unittest.addModuleCleanup(p.stop)

class FakeKube:
    dry_run = False

    def __init__(self, live, cluster=None):
        self.calls, self.live = [], live
        self.cluster = cluster or {}          # kubectl get <what> -> items (macon/leftovers.py)

    def run(self, args, input=None, check=True, capture=True):
        items = self.cluster.get(args[1], []) if args[:1] == ["get"] else []
        if args[:1] == ["delete"]:
            self.calls.append(("delete", args[1], args[2]))
        return types.SimpleNamespace(returncode=0, stdout=json.dumps({"items": items}), stderr="")

    def delete_namespace(self, ns):
        self.calls.append(("delete", "Namespace", ns))

    def reachable(self):
        return True

    def live_nodes(self):
        return self.live

    def apply(self, docs):
        self.calls += [("apply", d["kind"], d["metadata"]["name"]) for d in docs]

    def delete(self, docs, wait=True):
        self.calls += [("delete", d["kind"], d["metadata"]["name"]) for d in docs]

    def ensure_namespace(self, ns, labels=None):
        self.calls.append(("ns", ns))

    def rollout_status(self, ns, name, timeout_s=300):
        pass

    def rollout_restart(self, ns, name, timeout_s=300):
        self.calls.append(("restart", ns, name))

    def wait_jobs(self, jobs, timeout_s, poll_s=10, expected_s=None, label="load"):
        return {f"{ns}/{n}": "complete" for ns, n in jobs}

    def logs(self, ns, target):
        return "log\n"


def fake_app():
    m = types.ModuleType("macon.apps.ubench")
    m.render = lambda app, sc: [f"kind: Deployment\napiVersion: apps/v1\nmetadata: {{name: web, namespace: {app['namespace']}}}\n"]
    m.agent_conf = lambda app, sc: {"name": app["name"]}
    m.metrics_conf = lambda app, sc: {"app_qos": "q"}
    m.load_job = lambda app, sc, seed, run: [
        f"kind: Job\napiVersion: batch/v1\nmetadata: {{name: load, namespace: {app['namespace']}}}\n---\n"
        "kind: Secret\napiVersion: v1\nmetadata: {name: s}\n"]
    return m


def fake_agents():
    m = types.ModuleType("macon.agents")
    m.render = lambda sc, arm, run: ["kind: Namespace\napiVersion: v1\nmetadata: {name: macon-agents}\n---\n"
                                     "kind: Deployment\napiVersion: apps/v1\n"
                                     "metadata: {name: agent-d1, namespace: macon-agents}\n"]
    m.collect = lambda sc, run, outdir: open(os.path.join(outdir, "events.jsonl"), "w").close()
    return m


class Order(unittest.TestCase):
    def test_rotated_per_seed(self):
        self.assertEqual(runner.run_order(["none", "cloud", "reactive"], [11, 12, 13, 14]), [
            ("none", 11), ("cloud", 11), ("reactive", 11),
            ("cloud", 12), ("reactive", 12), ("none", 12),
            ("reactive", 13), ("none", 13), ("cloud", 13),
            ("none", 14), ("cloud", 14), ("reactive", 14)])


class CloudArm(unittest.TestCase):
    def test_patches_migrable_components_to_the_cloud(self):
        app = types.ModuleType("macon.apps.ubench")
        app.agent_conf = lambda a, s: {"components": {"web": {"deployment": "web"},
                                                      "logic": {"deployment": "logic", "migrable": True}}}
        sc = scenario.load(REPO / "scenarios" / "dash-check6.yaml")
        kube = FakeKube([])
        kube.run = lambda args, **kw: kube.calls.append(("run",) + tuple(args))
        with mock.patch.object(plugins, "app_module", lambda t, log=print: app):
            runner.place_on_cloud(sc, kube, log=lambda *a: None)
        patches = [c for c in kube.calls if c[0] == "run"]
        self.assertEqual(len(patches), 1)
        self.assertIn("logic", patches[0])
        self.assertIn('{"spec": {"template": {"spec": {"nodeSelector": {"continuum/name": "cloud-1"}}}}}', patches[0])

    def test_arm_policy(self):
        sc = scenario.load(REPO / "scenarios" / "dash-check6.yaml")
        self.assertEqual(runner.arm_policy(sc, "cloud"), ("cloud", {}))
        self.assertEqual(runner.arm_policy(sc, "reactive"), ("reactive", {"return": "rule"}))
        self.assertEqual(runner.arm_policy(sc, "proactive")[0], "proactive")


class RunLoop(unittest.TestCase):
    def test_arms_x_seeds(self):
        sc = scenario.load(REPO / "scenarios" / "example.yaml")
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
            res = runner.run(sc, post_s=0, settle_s=0, log=lambda *a: None)
            self.assertEqual([r["status"] for r in res], ["ok"] * 4)
            self.assertEqual(sorted(os.listdir(tmp)), ["example-none-s1", "example-none-s2",
                                                       "example-reactive-s1", "example-reactive-s2"])
            out = Path(tmp) / "example-reactive-s1"
            m = json.loads((out / "manifest.json").read_text())
            self.assertEqual((m["arm"], m["seed"], m["policy"], m["git"]["sha"]), ("reactive", 1, "reactive", "abc"))
            self.assertTrue({"start", "load_start", "load_end", "end"} <= set(m["times"]))
            self.assertTrue((out / "events.jsonl").exists())
            self.assertTrue((out / "apps" / "app1" / "metrics.conf").exists())
            self.assertNotIn("Secret", (out / "load.yaml").read_text())
            self.assertFalse((Path(tmp) / "example-none-s1" / "events.jsonl").exists())
            # agents deployed only in the reactive arm, deleted after each run, namespace kept
            applied = [c for c in kube.calls if c[:2] == ("apply", "Deployment") and c[2] == "agent-d1"]
            self.assertEqual(len(applied), 2)
            self.assertNotIn(("delete", "Namespace", "macon-agents"), kube.calls)
            # refuses to overwrite results
            with self.assertRaisesRegex(RuntimeError, "already exist"):
                runner.run(sc, post_s=0, settle_s=0, log=lambda *a: None)

    def test_refuses_to_run_next_to_leftovers(self):
        sc = scenario.load(REPO / "scenarios" / "example.yaml")
        live = {f"k3d-continuum-agent-{i}": {"name": n["name"], "tier": n["tier"], "parent": n["parent"] or ""}
                for i, n in enumerate(sc["nodes"])}
        other = {"metadata": {"name": "app-chain", "labels": {"macon/scenario": "cnp-ablation"}}}
        kube = FakeKube(live, {"namespaces": [other]})
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"MACON_RESULTS_DIR": tmp}), \
                mock.patch.object(runner, "Kube", lambda dry_run, log: kube), \
                mock.patch.object(runner, "_git", lambda: {"sha": "abc", "dirty": False}):
            with self.assertRaisesRegex(RuntimeError, "app-chain: app of scenario cnp-ablation"):
                runner.run(sc, post_s=0, settle_s=0, log=lambda *a: None)
            self.assertEqual(os.listdir(tmp), [])      # nothing ran

    def test_failed_agents_stop_the_series(self):
        sc = scenario.load(REPO / "scenarios" / "example.yaml")
        sc["seeds"] = [1, 2]
        live = {f"k3d-continuum-agent-{i}": {"name": n["name"], "tier": n["tier"], "parent": n["parent"] or ""}
                for i, n in enumerate(sc["nodes"])}
        kube = FakeKube(live)
        agents_mod, seen = fake_agents(), []
        agents_mod.collect = lambda sc, run, outdir: {}
        agents_mod.check = lambda sc, names, counts: seen.append((names, counts)) or [
            "agent-d1: no events (never logged in to XMPP? see agent-d1/agent.log)"]
        mods = {"macon.apps.ubench": fake_app(), "macon.agents": agents_mod}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(sys.modules, mods), \
                mock.patch.dict(os.environ, {"MACON_RESULTS_DIR": tmp}), \
                mock.patch.object(runner, "Kube", lambda dry_run, log: kube), \
                mock.patch.object(runner, "_git", lambda: {"sha": "abc", "dirty": False}):
            plugins._warned.clear()
            with self.assertRaisesRegex(RuntimeError, "agents failed in example-reactive-s1: agent-d1: no events"):
                runner.run(sc, post_s=0, settle_s=0, log=lambda *a: None)
            self.assertEqual(seen, [(["agent-d1"], {})])          # checked once, then stopped
            m = json.loads((Path(tmp) / "example-reactive-s1" / "manifest.json").read_text())
            self.assertEqual(m["status"], "agents-failed")
            self.assertEqual(len(m["agent_problems"]), 1)
            self.assertIn("end", m["times"])
            self.assertFalse((Path(tmp) / "example-reactive-s2").exists())
            # the agents were still removed after the failed run
            self.assertIn(("delete", "Deployment", "agent-d1"), kube.calls)


if __name__ == "__main__":
    unittest.main()
