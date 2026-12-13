"""macon/prepull.py and Kube.wait_jobs timing from the container start (fakes, no Docker).

    python3 -m unittest macon.tests.test_prepull
"""
import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from macon import kube as kube_mod, prepull, progress

K6 = "grafana/k6@sha256:" + "a" * 64
APP = "ghcr.io/x/app@sha256:" + "b" * 64


def dep(image, pull="IfNotPresent", cp=False, kind="Deployment"):
    spec = {"containers": [{"name": "c", "image": image, "imagePullPolicy": pull}]}
    if cp:
        spec["nodeSelector"] = {prepull.CP_LABEL: "true"}
    return {"kind": kind, "spec": {"template": {"spec": spec}}}


class ImagesOf(unittest.TestCase):
    def test_skips_never_and_marks_control_plane(self):
        docs = [dep(K6, cp=True, kind="Job"), dep(APP), dep("qos-app:dev", pull="Never"), {"kind": "Service"}]
        self.assertEqual(prepull.images_of(docs), [(K6, True), (APP, False)])


class Prepull(unittest.TestCase):
    def setUp(self):
        self.pulled = []
        self.have = {("k3d-continuum-server-0", K6)}          # k6 already on the server

        def run(cmd, **kw):
            if cmd[:2] == ["docker", "ps"]:
                return SimpleNamespace(returncode=0, stdout="k3d-continuum-server-0 server\n"
                                       "k3d-continuum-agent-0 agent\nk3d-continuum-agent-1 agent\n"
                                       "k3d-continuum-serverlb loadbalancer\n")
            node, image = cmd[2], cmd[-1]
            if cmd[3:5] == ["crictl", "inspecti"]:
                return SimpleNamespace(returncode=0 if (node, image) in self.have else 1, stdout="", stderr="")
            if cmd[3:5] == ["crictl", "pull"]:
                self.pulled.append((node, image))
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            raise AssertionError(cmd)
        self.run = run
        self.kube = SimpleNamespace(dry_run=False, run=lambda args, check=True: SimpleNamespace(
            returncode=0, stdout=json.dumps({"items": [dep(APP)]})))
        self.sc = {"apps": [{"name": "a", "type": "x", "namespace": "app-a"}], "infra": {"backend": "k3d"}}
        mod = SimpleNamespace(load_job=lambda app, sc, seed, run_id: [
            "kind: Job\nspec:\n  template:\n    spec:\n      nodeSelector: {node-role.kubernetes.io/control-plane: 'true'}\n"
            f"      containers: [{{name: k6, image: '{K6}'}}]\n"])
        p = mock.patch.object(prepull.plugins, "app_module", return_value=mod)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"MACON_NO_PROGRESS": "1"})
        p.start()
        self.addCleanup(p.stop)

    def test_pulls_only_what_is_missing_where_it_is_needed(self):
        lines = []
        done = prepull.prepull(self.sc, self.kube, 1, "r", log=lines.append, run=self.run)
        self.assertEqual(sorted(done), [("k3d-continuum-agent-0", APP), ("k3d-continuum-agent-1", APP)])
        self.assertEqual(sorted(self.pulled), sorted(done))
        self.assertIn("downloading 1 image(s) into 2 node(s)", lines[0])

    def test_nothing_missing(self):
        self.have |= {("k3d-continuum-agent-0", APP), ("k3d-continuum-agent-1", APP)}
        lines = []
        self.assertEqual(prepull.prepull(self.sc, self.kube, 1, "r", log=lines.append, run=self.run), [])
        self.assertIn("on every node", lines[0])
        self.assertEqual(self.pulled, [])

    def test_failure_is_reported(self):
        def run(cmd, **kw):
            if cmd[3:5] == ["crictl", "pull"]:
                return SimpleNamespace(returncode=1, stdout="", stderr="rpc error: not found")
            return self.run(cmd, **kw)
        with self.assertRaises(RuntimeError) as cm:
            prepull.prepull(self.sc, self.kube, 1, "r", log=lambda *_: None, run=run)
        self.assertIn("rpc error: not found", str(cm.exception))

    def test_other_backends_and_dry_run_skip(self):
        self.assertEqual(prepull.prepull({**self.sc, "infra": {"backend": "existing"}}, self.kube, 1, "r",
                                         run=self.run), [])
        self.kube.dry_run = True
        self.assertEqual(prepull.prepull(self.sc, self.kube, 1, "r", run=self.run), [])


class WaitFromStart(unittest.TestCase):
    """The bar and the timeout count from the container start, not from the Job's creation."""

    def test_started_time_and_states(self):
        k = kube_mod.Kube()
        polls = {"n": 0}

        def run(args, check=True, **kw):
            if args[3:5] == ["job", "k6-load"]:
                polls["n"] += 1
                done = polls["n"] >= 3
                return SimpleNamespace(returncode=0, stdout=json.dumps(
                    {"status": {"conditions": [{"type": "Complete", "status": "True"}] if done else []}}))
            if args[3] == "pods":
                if polls["n"] < 2:
                    st = {"containerStatuses": [{"state": {"waiting": {"reason": "ContainerCreating"}}}]}
                else:
                    st = {"containerStatuses": [{"state": {"running": {"startedAt": "2026-12-13T22:40:05Z"}}}]}
                return SimpleNamespace(returncode=0, stdout=json.dumps({"items": [{"status": st}]}))
            raise AssertionError(args)
        k.run = run
        with mock.patch.object(kube_mod.time, "sleep"), mock.patch.dict(os.environ, {"MACON_NO_PROGRESS": "1"}):
            states = k.wait_jobs([("app-a", "k6-load")], 100, poll_s=0, expected_s=60)
        self.assertEqual(states, {"app-a/k6-load": "complete"})
        self.assertEqual(k.jobs_started, "2026-12-13T22:40:05Z")

    def test_job_started_reasons(self):
        k = kube_mod.Kube()
        k.run = lambda args, check=True, **kw: SimpleNamespace(returncode=0, stdout=json.dumps({"items": []}))
        self.assertEqual(k.job_started("ns", "j"), (None, "no pod yet"))


class CountTest(unittest.TestCase):
    def test_count_lines_off_a_terminal(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MACON_NO_PROGRESS": ""}):
            c = progress.Count("images", 2, stream=out)
            c.step("grafana/k6 on server-0")
            c.step("app on agent-1")
            c.close()
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn(" 50%  1/2", lines[0])
        self.assertIn("100%  2/2", lines[1])


if __name__ == "__main__":
    unittest.main()
