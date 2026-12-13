"""macon/hostsetup.py: `macon setup` plans and installs what is missing (all fakes).

    python3 -m unittest macon.tests.test_hostsetup
"""
import subprocess
import unittest
from types import SimpleNamespace

from macon import cli, hostsetup


class Fake:
    """A machine: which tools exist and what `docker info` / `docker compose` answer."""

    def __init__(self, have=("docker", "apt-get", "sudo", "curl"), info=(0, "29.1"), compose=0, wsl=False,
                 uid=1000, groups=(), tools_off=(), apt_fails=()):
        self.have, self.info, self.compose = set(have), info, compose
        self.wsl, self._uid, self.members = wsl, uid, list(groups)
        self.tools_off, self.apt_fails = list(tools_off), set(apt_fails)
        self.cmds, self.installed_tools, self.lines = [], [], []

    def run(self, cmd, timeout=20):
        if cmd[:2] == ["docker", "info"]:
            return self.info
        if cmd[:2] == ["docker", "compose"]:
            return (self.compose, "2.40")
        return (0, "")

    def proc_run(self, cmd, check=True, **kw):
        self.cmds.append(cmd)
        if "apt-get" in cmd and "install" in cmd and any(p in self.apt_fails for p in cmd):
            if check:
                raise subprocess.CalledProcessError(100, cmd)
            return SimpleNamespace(returncode=100)
        return SimpleNamespace(returncode=0)

    def setup(self, **kw):
        kw.setdefault("interactive", True)
        return hostsetup.Setup(run=self.run, which=lambda n: f"/usr/bin/{n}" if n in self.have else None,
                               is_wsl=lambda: self.wsl, uid=lambda: self._uid, user="marco",
                               groups=lambda: self.members, out=self.lines.append, ask=lambda q: "y",
                               proc_run=self.proc_run,
                               tools_status=lambda: list(self.tools_off),
                               tools_install=self.installed_tools.extend,
                               fetch=lambda url, f: f.write(b"#!/bin/sh\n"), **kw)

    def flat(self):
        return [" ".join(c) for c in self.cmds]


class PlanTest(unittest.TestCase):
    def test_all_present_plans_nothing(self):
        f = Fake()
        self.assertEqual(f.setup().plan(), [])

    def test_fresh_ubuntu_installs_docker_group_and_tools(self):
        f = Fake(have=("apt-get", "sudo"), tools_off=("k3d", "kubectl", "buildx"))
        whats = [a.what for a in f.setup().plan()]
        self.assertTrue(whats[0].startswith("Docker Engine + compose v2"))
        self.assertEqual(whats[1], "add marco to the docker group")
        self.assertEqual(whats[2], "curl (apt)")
        self.assertIn("k3d, kubectl, buildx", whats[3])

    def test_wsl_without_docker_only_notes(self):
        f = Fake(have=("apt-get", "sudo", "curl"), wsl=True)
        s = f.setup()
        self.assertEqual(s.plan(), [])
        self.assertIn("Docker Desktop", s.notes[0])

    def test_compose_missing(self):
        f = Fake(compose=1)
        self.assertEqual([a.what for a in f.setup().plan()], ["docker compose v2 (apt)"])

    def test_permission_denied_adds_group_or_asks_relogin(self):
        f = Fake(info=(1, "permission denied while trying to connect to the Docker daemon socket"))
        self.assertEqual([a.what for a in f.setup().plan()], ["add marco to the docker group"])
        f = Fake(info=(1, "permission denied"), groups=("marco",))
        s = f.setup()
        self.assertEqual(s.plan(), [])
        self.assertTrue(s.relogin)

    def test_daemon_down_is_started(self):
        f = Fake(info=(1, "Cannot connect to the Docker daemon"))
        self.assertEqual([a.what for a in f.setup().plan()], ["start the docker service"])


class InstallTest(unittest.TestCase):
    def test_fresh_machine_end_to_end(self):
        f = Fake(have=("apt-get", "sudo", "curl"), tools_off=("k3d",))
        s = f.setup()
        with unittest.mock.patch.object(hostsetup.subprocess, "run") as sudo_v:
            self.assertEqual(s.main(yes=True), 0)
        sudo_v.assert_called_once_with(["sudo", "-v"], check=True)
        cmds = f.flat()
        self.assertIn("sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io docker-compose-v2", cmds)
        self.assertIn("sudo systemctl enable --now docker", cmds)
        self.assertIn("sudo usermod -aG docker marco", cmds)
        self.assertEqual(f.installed_tools, ["k3d"])
        self.assertTrue(any("log out and in" in l for l in f.lines))

    def test_get_docker_fallback(self):
        f = Fake(have=("apt-get", "sudo", "curl"), apt_fails=("docker.io",))
        s = f.setup()
        with unittest.mock.patch.object(hostsetup.subprocess, "run"):
            s.main(yes=True)
        self.assertTrue(any(c[:2] == ["sudo", "sh"] and c[2].endswith("-get-docker.sh") for c in f.cmds))

    def test_compose_falls_back_to_the_plugin_package(self):
        f = Fake(compose=1, apt_fails=("docker-compose-v2",))
        with unittest.mock.patch.object(hostsetup.subprocess, "run"), \
                unittest.mock.patch.object(hostsetup.doctor, "main", return_value=0):
            f.setup().main(yes=True)
        self.assertTrue(any("docker-compose-plugin" in c for c in f.flat()))

    def test_root_needs_no_sudo(self):
        f = Fake(have=("apt-get", "curl"), uid=0)
        with unittest.mock.patch.object(hostsetup.subprocess, "run") as sudo_v:
            f.setup().main(yes=True)
        sudo_v.assert_not_called()
        self.assertFalse(any(c[0] == "sudo" for c in f.cmds))

    def test_dry_run_and_refusal_install_nothing(self):
        f = Fake(compose=1)
        self.assertEqual(f.setup().main(dry_run=True), 0)
        self.assertEqual(f.cmds, [])
        s = f.setup()
        s.ask = lambda q: "n"
        self.assertEqual(s.main(), 1)
        self.assertEqual(f.cmds, [])
        s = f.setup(interactive=False)
        self.assertEqual(s.main(), 1)                 # no terminal, no --yes: only the plan
        self.assertEqual(f.cmds, [])

    def test_nothing_to_do_runs_doctor(self):
        f = Fake()
        with unittest.mock.patch.object(hostsetup.doctor, "main", return_value=0) as doc:
            self.assertEqual(f.setup().main(), 0)
        doc.assert_called_once()

    def test_cli(self):
        with unittest.mock.patch.object(hostsetup, "main", return_value=0) as m:
            self.assertEqual(cli.main(["setup", "--yes"]), 0)
        m.assert_called_once_with(yes=True, dry_run=False)


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
