"""macon selftest with fakes (no cluster, no Docker)."""
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from macon import selftest
from macon.tests.test_leftovers import SC, ns
from macon.tests.test_runner import FakeKube


def write_run(tmp, events_of):
    for agent, kinds in events_of.items():
        d = Path(tmp) / agent
        d.mkdir(parents=True)
        (d / "events.jsonl").write_text("".join(json.dumps({"kind": k}) + "\n" for k in kinds))


OK = {"status": "ok", "health": {"ok": True, "stall_s": 0}}


class CheckRun(unittest.TestCase):
    def test_healthy_agent_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_run(tmp, {"agent-d1": ["agent_started", "migration_done"], "agent-d2": ["agent_started"]})
            self.assertEqual(selftest.check_run(OK, tmp, agent_arm=True), [])

    def test_agents_that_never_started_or_never_moved(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_run(tmp, {"agent-d1": ["kubeconfig_loaded"]})
            self.assertEqual(selftest.check_run(OK, tmp, agent_arm=True),
                             ["agent-d1: no agent_started event",
                              "no migration: the load did not trigger the agents"])

    def test_no_events_at_all(self):
        # the SPADE 4.3 crash: pods down, run reported ok, no events
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn("no agent events collected", selftest.check_run(OK, tmp, agent_arm=True))

    def test_failed_status_stall_and_agent_problems(self):
        m = {"status": "agents-failed", "agent_problems": ["agent-d1: restarted 3 times"],
             "health": {"ok": False, "stall_s": 295}}
        problems = selftest.check_run(m, "/nonexistent", agent_arm=False)
        self.assertEqual(problems[0], "status agents-failed")
        self.assertIn("agent-d1: restarted 3 times", problems)
        self.assertIn("stalled 295 s", problems[2])


class NodeMemory(unittest.TestCase):
    def test_parses_docker_stats(self):
        out = ("k3d-continuum-agent-0\t974.2MiB / 1GiB\nk3d-continuum-agent-4\t792.8MiB / 3GiB\n"
               "k3d-continuum-serverlb\t9MiB / 9.7GiB\nother\t1GiB / 2GiB\n")
        run = lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=out)
        mem = selftest.node_memory("continuum", run=run)
        self.assertEqual(sorted(mem), ["k3d-continuum-agent-0", "k3d-continuum-agent-4"])
        self.assertAlmostEqual(mem["k3d-continuum-agent-0"][0], 974.2)
        self.assertEqual(mem["k3d-continuum-agent-0"][1], 1024)


class Leftovers(unittest.TestCase):
    def run_phase(self, clean, yes=False, answer="n"):
        kube = FakeKube({}, {"namespaces": [ns("app-app1"), ns("app-chain", "cnp-ablation")]})
        t = selftest.SelfTest(SC, kube, clean=clean, yes=yes, out=lambda *a: None, ask=lambda q: answer)
        t.leftover_check()
        return t, [c for c in kube.calls if c[0] == "delete"]

    def test_reported_as_fail_without_clean(self):
        t, deleted = self.run_phase(clean=False)
        self.assertTrue(t.failed())
        self.assertEqual(deleted, [])

    def test_clean_asks_and_respects_no(self):
        t, deleted = self.run_phase(clean=True, answer="n")
        self.assertTrue(t.failed())
        self.assertEqual(deleted, [])

    def test_clean_removes_after_yes(self):
        t, deleted = self.run_phase(clean=True, answer="s")
        self.assertEqual(deleted, [("delete", "Namespace", "app-chain")])


class Cluster(unittest.TestCase):
    def backend(self):
        b = types.SimpleNamespace(applied=False)
        b.plan = lambda sc, log=None: [] if b.applied else ["fog-1: limits cpus 3 -> 2", "edge-1: netem on 6 links"]
        b.up = lambda sc, yes=False, log=None: setattr(b, "applied", True)
        return b

    def run_phase(self, clean, answer):
        b = self.backend()
        kube = FakeKube({}, {"nodes": []})
        sc = dict(SC, path="scenarios/selftest.yaml")
        t = selftest.SelfTest(sc, kube, clean=clean, out=lambda *a: None, ask=lambda q: answer)
        with mock.patch.object(selftest.infra, "of", lambda sc: b):
            t.cluster()
        return t, b

    def test_differences_fail_and_say_what_to_run(self):
        t, b = self.run_phase(clean=False, answer="y")
        self.assertFalse(b.applied)
        self.assertTrue(t.failed())
        self.assertTrue(any("--yes" in r[2] for r in t.results if r[0] == selftest.FAIL))

    def test_clean_applies_them_after_yes(self):
        t, b = self.run_phase(clean=True, answer="y")
        self.assertTrue(b.applied)
        self.assertFalse(t.failed())

    def test_clean_respects_no(self):
        t, b = self.run_phase(clean=True, answer="n")
        self.assertFalse(b.applied)
        self.assertTrue(t.failed())


class Smoke(unittest.TestCase):
    def test_not_started_after_a_fail(self):
        t = selftest.SelfTest(SC, FakeKube({}), out=lambda *a: None)
        t.add(selftest.FAIL, "something")
        with mock.patch.object(selftest.runner, "run") as run:
            t.smoke()
        run.assert_not_called()

    def test_quick_skips_it(self):
        t = selftest.SelfTest(SC, FakeKube({}), quick=True, out=lambda *a: None)
        with mock.patch.object(selftest.runner, "run") as run:
            t.smoke()
        run.assert_not_called()
        self.assertFalse(t.failed())


if __name__ == "__main__":
    unittest.main()
