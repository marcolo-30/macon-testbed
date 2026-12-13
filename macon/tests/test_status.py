"""macon/status.py: one screen of what the testbed is doing (fake cluster).

    python3 -m unittest macon.tests.test_status
"""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macon import cli, status


def node(ready=True, disk=False):
    conds = [{"type": "Ready", "status": "True" if ready else "False"},
             {"type": "DiskPressure", "status": "True" if disk else "False"}]
    return {"status": {"conditions": conds}}


class FakeKube:
    def __init__(self, reachable=True, started=(time.time() - 125, "running"), disk=False):
        self._reachable, self.started, self.disk = reachable, started, disk

    def reachable(self):
        return self._reachable

    def job_started(self, ns, name):
        return self.started

    def run(self, args, check=True, **kw):
        if args[:2] == ["get", "nodes"]:
            out = {"items": [node(), node(disk=self.disk), node(ready=False)]}
        elif args[:2] == ["get", "jobs"]:
            out = {"items": [{"metadata": {"namespace": "app-chain", "name": "k6-load",
                                           "creationTimestamp": "2026-12-13T22:30:00Z"}, "status": {"active": 1}}]}
        elif args[:2] == ["get", "pods"]:
            out = {"items": [
                {"metadata": {"namespace": "macon-agents", "name": "agent-1"}, "status": {"phase": "Running"}},
                {"metadata": {"namespace": "observability", "name": "netprobe-x"},
                 "spec": {"containers": [{"name": "netprobe", "image": "netprobe:dev"}]},
                 "status": {"phase": "Pending", "containerStatuses": [
                     {"name": "netprobe", "state": {"waiting": {"reason": "ErrImageNeverPull"}}}]}}]}
        elif "logs" in args:
            return SimpleNamespace(returncode=0, stdout="running (02m05.0s), 012/100 VUs, 1500 complete\n")
        else:
            raise AssertionError(args)
        return SimpleNamespace(returncode=0, stdout=json.dumps(out))


def docker_ps(cmd, **kw):
    return SimpleNamespace(returncode=0, stdout="macon-prometheus-1\tUp 2 hours\nmacon-grafana-1\tExited (1)\n")


class StatusTest(unittest.TestCase):
    def test_one_screen(self):
        lines = []
        with tempfile.TemporaryDirectory() as d:
            run = Path(d) / "selftest-reactive-s1"
            run.mkdir()
            (run / "manifest.json").write_text(json.dumps({"status": "running", "times": {"start": {"utc": "T"}}}))
            code = status.report(FakeKube(disk=True), out=lines.append, run=docker_ps, results=Path(d))
        text = "\n".join(lines)
        self.assertEqual(code, 0)
        self.assertIn("management plane: 1/2 containers up; not up: macon-grafana-1", text)
        self.assertIn("cluster: 2/3 nodes Ready; DiskPressure on some node", text)
        self.assertIn("load: app-chain/k6-load running for 2m0", text)
        self.assertIn("k6: running (02m05.0s)", text)
        self.assertIn("agents: 1/1 pods running", text)
        self.assertIn("netprobe-x", text)
        self.assertIn("latest run: selftest-reactive-s1 (running, started T)", text)

    def test_load_not_started(self):
        lines = []
        status.report(FakeKube(started=(None, "ContainerCreating")), out=lines.append, run=docker_ps,
                      results=Path("/nonexistent"))
        self.assertTrue(any("not running yet (ContainerCreating)" in l for l in lines))

    def test_cluster_down(self):
        lines = []
        self.assertEqual(status.report(FakeKube(reachable=False), out=lines.append, run=docker_ps), 1)
        self.assertIn("cluster: not reachable", lines[-1])

    def test_cli(self):
        with mock.patch.object(status, "main", return_value=0) as m:
            self.assertEqual(cli.main(["status"]), 0)
        m.assert_called_once()


if __name__ == "__main__":
    unittest.main()
