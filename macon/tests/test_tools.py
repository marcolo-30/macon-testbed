"""macon/tools.py: pinned k3d / kubectl / buildx without sudo (fake downloads).

    python3 -m unittest macon.tests.test_tools
"""
import hashlib
import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from macon import cli, tools

REPO = Path(__file__).resolve().parents[2]
BODY = b"fake binary\n"
GOOD = hashlib.sha256(BODY).hexdigest()


def lock_with(sha=GOOD):
    return {"k3d": {"version": "v5.9.0", "url": "https://example/{version}/k3d-linux-{arch}", "dest": "bin",
                    "file": "k3d", "version_cmd": ["k3d", "version"], "sha256": {"amd64": sha, "arm64": sha}},
            "buildx": {"version": "v0.39.0", "url": "https://example/buildx-{version}.linux-{arch}",
                       "dest": "docker-plugin", "file": "docker-buildx", "version_cmd": ["docker", "buildx", "version"],
                       "sha256": {"amd64": sha, "arm64": sha}}}


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = Path(self.tmp.name) / "bin"
        self.docker = Path(self.tmp.name) / "docker"
        for p in (mock.patch.object(tools, "bin_dir", return_value=self.bin),
                  mock.patch.dict(os.environ, {"DOCKER_CONFIG": str(self.docker)})):
            p.start()
            self.addCleanup(p.stop)
        self.urls = []

    def fetcher(self, url, out):
        self.urls.append(url)
        out.write(BODY)

    def install(self, **kw):
        kw.setdefault("lock", lock_with())
        return tools.install(machine="x86_64", fetcher=self.fetcher, log=lambda *_: None, **kw)

    def test_the_shipped_lock_is_valid_and_matches_the_readme(self):
        lock = tools.load_lock()
        self.assertEqual(sorted(lock), ["buildx", "k3d", "kubectl"])
        readme = (REPO / "README.md").read_text()
        tested = re.search(r"\*\*Tested with:\*\*(.*)", readme).group(1)
        for name in ("k3d", "kubectl"):
            self.assertIn(f"{name} {lock[name]['version']}", tested)
            self.assertEqual(sorted(lock[name]["sha256"]), ["amd64", "arm64"])

    def test_installs_to_bin_and_the_docker_plugin_folder(self):
        self.assertEqual(self.install(), ["k3d", "buildx"])
        self.assertEqual(self.urls, ["https://example/v5.9.0/k3d-linux-amd64",
                                     "https://example/buildx-v0.39.0.linux-amd64"])
        for p in (self.bin / "k3d", self.docker / "cli-plugins" / "docker-buildx"):
            self.assertEqual(p.read_bytes(), BODY)
            self.assertTrue(os.access(p, os.X_OK))

    def test_already_installed_is_skipped_unless_forced(self):
        self.install()
        self.urls.clear()
        self.assertEqual(self.install(), [])
        self.assertEqual(self.urls, [])
        self.assertEqual(self.install(names=["k3d"], force=True), ["k3d"])

    def test_checksum_mismatch_writes_nothing(self):
        (self.bin).mkdir()
        (self.bin / "k3d").write_bytes(b"old")
        with self.assertRaises(tools.ToolsError) as cm:
            self.install(lock=lock_with("0" * 64))
        self.assertIn("sha256 mismatch", str(cm.exception))
        self.assertEqual((self.bin / "k3d").read_bytes(), b"old")
        self.assertEqual(sorted(p.name for p in self.bin.iterdir()), ["k3d"])   # no temp file left
        self.assertFalse((self.docker / "cli-plugins" / "docker-buildx").exists())

    def test_dry_run_and_unknown_names(self):
        self.assertEqual(self.install(dry_run=True), [])
        self.assertFalse(self.bin.exists())
        with self.assertRaises(tools.ToolsError):
            self.install(names=["helm"])

    def test_arch(self):
        self.assertEqual(tools.arch("x86_64", "Linux"), "amd64")
        self.assertEqual(tools.arch("aarch64", "Linux"), "arm64")
        for m, s in (("x86_64", "Darwin"), ("riscv64", "Linux")):
            with self.assertRaises(tools.ToolsError):
                tools.arch(m, s)

    def test_bad_lock_is_rejected(self):
        bad = lock_with("not-a-hash")
        p = Path(self.tmp.name) / "lock.yaml"
        import yaml
        p.write_text(yaml.safe_dump(bad))
        with self.assertRaises(tools.ToolsError):
            tools.load_lock(p)

    def test_is_pinned(self):
        t = {"version": "v1.36.1"}
        self.assertTrue(tools.is_pinned(t, "Client Version: v1.36.1"))
        self.assertFalse(tools.is_pinned(t, "Client Version: v1.36.10"))
        self.assertFalse(tools.is_pinned(t, "Client Version: v1.36.1.2"))

    def test_add_to_path_puts_bin_first_once(self):
        self.bin.mkdir()
        with mock.patch.dict(os.environ, {"PATH": f"/usr/bin{os.pathsep}{self.bin}"}):
            tools.add_to_path()
            tools.add_to_path()
            self.assertEqual(os.environ["PATH"], f"{self.bin}{os.pathsep}/usr/bin")

    def test_status(self):
        lines = []

        def run(cmd, **kw):
            return mock.Mock(returncode=0, stdout="k3d version v5.8.3\n" if cmd[0] == "k3d" else "", stderr="")
        off = tools.status(lock=lock_with(), log=lines.append, which=lambda n: f"/bin/{n}", run=run)
        self.assertEqual(off, ["k3d", "buildx"])
        self.assertTrue(lines[0].startswith("  OTHER    k3d"))
        self.assertTrue(lines[1].startswith("  MISSING  buildx"))

    def test_cli(self):
        with mock.patch.object(tools, "main", return_value=0) as m:
            self.assertEqual(cli.main(["tools", "install", "k3d", "--dry-run"]), 0)
        self.assertEqual(m.call_args.args, ("install", ["k3d"]))
        self.assertTrue(m.call_args.kwargs["dry_run"])
        with mock.patch.object(tools, "main", side_effect=tools.ToolsError("sha256 mismatch")), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(cli.main(["tools", "install"]), 1)
        self.assertIn("ABORTED: sha256 mismatch", err.getvalue())


if __name__ == "__main__":
    unittest.main()
