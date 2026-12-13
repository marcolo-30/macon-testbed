"""Unit tests of the apps layer (macon/workloads.py), with a fake command runner.

  python3 -m unittest discover -s macon/tests -t .
"""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from macon import workloads
from macon.workloads import APP_MANIFEST, RBAC_MANIFEST, AGENT_SCRIPT, APP_DIR


class Fake:
    """Records commands; agent-kubeconfig.sh 'writes' its output file; `fail` makes
    the first command whose text contains it fail."""

    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def __call__(self, cmd):
        self.calls.append(cmd)
        if self.fail and self.fail in " ".join(cmd):
            raise subprocess.CalledProcessError(1, cmd)
        if cmd[0] == str(AGENT_SCRIPT):
            Path(cmd[2]).write_text("{}\n")


class WorkloadsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.kube = self.dir / "kubeconfig-continuum.yaml"
        self.kube.write_text("admin kubeconfig v1\n")
        self.gen = self.dir / "gen"
        self.fake = Fake()
        self.logs = []

    def tearDown(self):
        self.tmp.cleanup()

    def w(self, runner=None, **kw):
        return workloads.Workloads(kubeconfig=self.kube, runner=runner or self.fake, log=self.logs.append,
                                   state_path=self.gen / "apps-state.json",
                                   agent_kubeconfig=self.gen / "kubeconfig-macon-agent.yaml", **kw)

    def k(self, *args):
        return ["kubectl", "--kubeconfig", str(self.kube), *args]

    def test_first_up_runs_the_terraform_steps_in_order(self):
        self.assertEqual(self.w().up(), ["image", "app", "rbac"])
        agent = str(self.gen / "kubeconfig-macon-agent.yaml")
        self.assertEqual(self.fake.calls, [
            ["docker", "build", "-t", "qos-app:dev", str(APP_DIR)],
            ["k3d", "image", "import", "qos-app:dev", "-c", "continuum"],
            self.k("apply", "-f", str(APP_MANIFEST)),
            self.k("-n", "apps", "rollout", "restart", "deploy/qos-app"),
            self.k("-n", "apps", "rollout", "status", "deploy/qos-app", "--timeout=180s"),
            self.k("apply", "-f", str(RBAC_MANIFEST)),
            [str(AGENT_SCRIPT), str(self.kube), agent],
        ])
        state = json.loads((self.gen / "apps-state.json").read_text())
        self.assertEqual(sorted(state), ["app", "image", "rbac"])
        self.assertNotIn("admin kubeconfig", json.dumps(state))   # only its hash

    def test_paths_match_workloads_main_tf(self):
        self.assertEqual(workloads.AGENT_KUBECONFIG,
                         workloads.paths.workspace() / "workloads" / ".generated" / "kubeconfig-macon-agent.yaml")
        self.assertEqual(workloads.admin_kubeconfig("c2"),
                         workloads.paths.workspace() / "infra" / ".generated" / "kubeconfig-c2.yaml")
        for p in (APP_MANIFEST, RBAC_MANIFEST, AGENT_SCRIPT, APP_DIR / "Dockerfile"):
            self.assertTrue(p.exists(), p)

    def test_second_up_is_a_no_op(self):
        self.w().up()
        self.fake.calls.clear()
        self.assertEqual(self.w().up(), [])
        self.assertEqual(self.fake.calls, [])

    def test_new_cluster_redeploys_everything(self):
        self.w().up()
        self.fake.calls.clear()
        self.kube.write_text("admin kubeconfig v2 (recreated cluster)\n")
        self.assertEqual(self.w().up(), ["image", "app", "rbac"])
        self.assertEqual(self.fake.calls[1][:3], ["k3d", "image", "import"])

    def test_manifest_change_cascades_from_app(self):
        self.w().up()
        state = json.loads((self.gen / "apps-state.json").read_text())
        state["app"]["manifest"] = "old"
        (self.gen / "apps-state.json").write_text(json.dumps(state))
        self.assertEqual(self.w().plan()[0], ["app", "rbac"])

    def test_image_change_restarts_the_deployment(self):
        self.w().up()
        state = json.loads((self.gen / "apps-state.json").read_text())
        state["image"]["context"] = "old"
        (self.gen / "apps-state.json").write_text(json.dumps(state))
        self.fake.calls.clear()
        self.w().up()
        self.assertIn(self.k("-n", "apps", "rollout", "restart", "deploy/qos-app"), self.fake.calls)

    def test_missing_agent_kubeconfig_reruns_rbac_only(self):
        self.w().up()
        (self.gen / "kubeconfig-macon-agent.yaml").unlink()
        self.assertEqual(self.w().plan()[0], ["rbac"])

    def test_cluster_name_and_force(self):
        self.w(cluster="c2").up()
        self.assertIn(["k3d", "image", "import", "qos-app:dev", "-c", "c2"], self.fake.calls)
        self.assertEqual(self.w(cluster="c2").plan(force=True)[0], ["image", "app", "rbac"])

    def test_failure_keeps_completed_steps(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.w(runner=Fake(fail="rollout status")).up()
        state = json.loads((self.gen / "apps-state.json").read_text())
        self.assertEqual(sorted(state), ["image"])
        self.assertEqual(self.w().plan()[0], ["app", "rbac"])

    def test_dry_run_prints_and_writes_nothing(self):
        self.assertEqual(self.w(dry_run=True).up(), ["image", "app", "rbac"])
        self.assertEqual(self.fake.calls, [])
        self.assertFalse(self.gen.exists())
        self.assertTrue(any(line.startswith("+ docker build -t qos-app:dev") for line in self.logs))

    def test_up_without_cluster_aborts(self):
        self.kube.unlink()
        with self.assertRaises(SystemExit):
            self.w().up()
        self.assertEqual(self.fake.calls, [])

    def test_down_deletes_manifests_and_files_ignoring_errors(self):
        self.w().up()
        self.fake.calls.clear()
        self.w(runner=Fake(fail="delete")).down()
        self.assertFalse((self.gen / "kubeconfig-macon-agent.yaml").exists())
        self.assertFalse((self.gen / "apps-state.json").exists())
        fake = Fake()
        self.w(runner=fake).down()   # idempotent
        self.assertEqual(fake.calls, [
            self.k("delete", "-f", str(RBAC_MANIFEST), "--ignore-not-found"),
            self.k("delete", "-f", str(APP_MANIFEST), "--ignore-not-found"),
        ])

    def test_down_without_cluster_only_removes_files(self):
        self.w().up()
        self.kube.unlink()
        fake = Fake()
        self.w(runner=fake).down()
        self.assertEqual(fake.calls, [])
        self.assertFalse((self.gen / "kubeconfig-macon-agent.yaml").exists())

    def test_status_is_offline(self):
        self.assertEqual(self.w().status(), ["image", "app", "rbac"])
        self.w().up()
        self.fake.calls.clear()
        self.assertEqual(self.w().status(), [])
        self.assertEqual(self.fake.calls, [])


if __name__ == "__main__":
    unittest.main()
