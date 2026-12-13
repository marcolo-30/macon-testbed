"""pip packaging: macon/paths.py, `macon doctor`, `macon init`, `macon stack` (fakes, no docker).

    python3 -m unittest macon.tests.test_packaging
"""
import io
import os
import re
import stat
import tempfile
try:
    import tomllib
except ImportError:        # Python 3.10
    tomllib = None
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import yaml

import macon
from macon import cli, doctor, paths, workspace

REPO = Path(__file__).resolve().parents[2]


class PathsTest(unittest.TestCase):
    def test_checkout_is_the_workspace_and_the_resource_root(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MACON_HOME", None)
            self.assertEqual(paths.checkout(), REPO)
            self.assertEqual(paths.workspace(), REPO)
            self.assertEqual(paths.resource_root(), REPO)
            self.assertEqual(paths.resource("k8s", "base", "netprobe.yaml"), REPO / "k8s/base/netprobe.yaml")

    def test_macon_home_wins(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"MACON_HOME": d}):
            self.assertEqual(paths.workspace(), Path(d).resolve())

    def test_installed_wheel_uses_data_and_cwd(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(paths, "data_dir", lambda: Path(d) / "_data"), \
                mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(Path, "cwd", lambda: Path(d)):
            os.environ.pop("MACON_HOME", None)
            self.assertEqual(paths.resource_root(), Path(d) / "_data")
            self.assertEqual(paths.workspace(), Path(d))

    def test_find_workspace_first_then_resources(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"MACON_HOME": d}):
            shipped = paths.find("apps/examples/hello.yaml")
            self.assertEqual(shipped, REPO / "apps/examples/hello.yaml")
            own = Path(d) / "apps/examples/hello.yaml"
            own.parent.mkdir(parents=True)
            own.write_text("components: {}\n")
            self.assertEqual(paths.find("apps/examples/hello.yaml"), own.resolve())
            self.assertEqual(paths.find("nope/x.yaml"), Path(d).resolve() / "nope/x.yaml")
            self.assertEqual(paths.find("/abs/x"), Path("/abs/x"))

    def test_shipped_paths_exist_and_cover_what_the_code_reads(self):
        for rel in paths.SHIPPED:
            self.assertTrue((REPO / rel).exists(), rel)
        src = "\n".join(p.read_text() for p in (REPO / "macon").rglob("*.py") if "tests" not in p.parts)
        for parts in re.findall(r'paths\.resource\(([^)]*)\)', src):
            if not parts.strip():
                continue
            rel = "/".join(re.findall(r'"([^"]+)"', parts))
            self.assertTrue(any(rel == s or rel.startswith(s + "/") for s in paths.SHIPPED), rel)

    def test_manifest_in_grafts_every_shipped_path(self):
        manifest = (REPO / "MANIFEST.in").read_text()
        for rel in paths.SHIPPED:
            self.assertIn(rel, manifest, rel)

    @unittest.skipIf(tomllib is None, "tomllib needs Python 3.11")
    def test_pyproject_metadata(self):
        meta = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]
        self.assertEqual(meta["name"], "macon-testbed")
        self.assertEqual(meta["scripts"]["macon"], "macon.cli:main")
        self.assertEqual(meta["requires-python"], ">=3.10")
        pin = (REPO / "macon/requirements.txt").read_text().split("PyYAML==")[1].split()[0]
        self.assertEqual(meta["dependencies"], [f"PyYAML>={pin},<7"])
        self.assertTrue(re.fullmatch(r"\d+\.\d+\.\d+(\.dev\d+|rc\d+)?", macon.__version__))


class FakeProc:
    def __init__(self, code=0, out=""):
        self.returncode, self.stdout, self.stderr = code, out, ""


class DoctorTest(unittest.TestCase):
    def doctor(self, responses, which=lambda n: f"/usr/bin/{n}", free=lambda p: True, mem=16000, wsl=False,
               ws=None, disk=100.0):
        calls = []

        def run(cmd, timeout=20):
            calls.append(cmd)
            for prefix, resp in responses.items():
                if " ".join(cmd).startswith(prefix):
                    return resp
            return 0, "ok"
        lines = []
        d = doctor.Doctor(run=run, which=which, port_free=free, mem_total_mb=lambda: mem,
                          is_wsl=lambda: wsl, workspace=ws or REPO, out=lines.append,
                          disk_free_gb=lambda path: disk)
        return d, d.check(), lines, calls

    def test_all_good(self):
        d, code, lines, _ = self.doctor({"docker info": (0, "29.0 16 17179869184"),
                                         "docker network ls": (0, "macon_default")})
        self.assertEqual(code, 0, lines)
        self.assertNotIn(doctor.FAIL, [r[0] for r in d.results])
        self.assertIn("PASS  memory: 16384 MB (Docker)", lines)

    def test_docker_down_fails_and_skips_docker_checks(self):
        d, code, lines, calls = self.doctor({"docker info": (1, "Cannot connect")})
        self.assertEqual(code, 1)
        self.assertTrue(any(l.startswith("FAIL  docker daemon not reachable") for l in lines))
        self.assertFalse(any(c[:2] == ["docker", "network"] for c in calls))

    def test_missing_tools(self):
        _, code, lines, _ = self.doctor({}, which=lambda n: None if n in ("k3d", "curl") else f"/bin/{n}")
        self.assertEqual(code, 1)
        self.assertTrue(any(l.startswith("FAIL  k3d not found") for l in lines))
        self.assertTrue(any(l.startswith("WARN  curl not found") for l in lines))

    def test_unpinned_tool_version_is_a_warning(self):
        _, code, lines, _ = self.doctor({"k3d version": (0, "k3d version v5.8.3"),
                                         "kubectl version": (0, "Client Version: v1.36.1")})
        self.assertEqual(code, 0, lines)
        self.assertTrue(any(l.startswith("WARN  k3d: k3d version v5.8.3 (tested: v5.9.0)") for l in lines))
        self.assertIn("PASS  kubectl: Client Version: v1.36.1", lines)
        self.assertTrue(any("`macon tools install k3d` installs v5.9.0" in l for l in lines))

    def test_disk_space(self):
        for free, status in ((50.0, "PASS"), (15.0, "WARN"), (5.5, "FAIL")):
            lines = []
            d = doctor.Doctor(run=lambda cmd, timeout=20: (0, "29.0 16 17179869184 /var/lib/docker"),
                              which=lambda n: f"/usr/bin/{n}", port_free=lambda p: True,
                              mem_total_mb=lambda: 16000, is_wsl=lambda: False, workspace=REPO,
                              out=lines.append, disk_free_gb=lambda path: free)
            d.check()
            disk = [l for l in lines if " disk: " in l or l.startswith(f"{status}  disk")]
            self.assertTrue(disk and disk[0].startswith(f"{status}  disk: {free:.1f} GB free"), (free, disk))

    def test_buildx_missing_is_a_warning(self):
        d, code, lines, _ = self.doctor({"docker info": (0, "29.0 16 17179869184"),
                                         "docker network ls": (0, "macon_default"),
                                         "docker buildx version": (1, "unknown command")})
        self.assertEqual(code, 0, lines)
        self.assertTrue(any(l.startswith("WARN  docker buildx missing") for l in lines))

    def test_ports_of_the_running_plane_pass_others_fail(self):
        ps = "0.0.0.0:3000->3000/tcp\n0.0.0.0:4317-4318->4317-4318/tcp\n"
        _, code, lines, _ = self.doctor({"docker ps": (0, ps), "docker info": (0, "29 1 17179869184")},
                                        free=lambda p: p != 9090)
        self.assertIn("PASS  port 4317 (OTel Collector (OTLP gRPC)) used by the running management plane", lines)
        self.assertIn("PASS  port 5222 (ejabberd (XMPP)) free", lines)
        self.assertTrue(any(l.startswith("FAIL  port 9090") for l in lines))
        self.assertEqual(code, 1)

    def test_published_ports(self):
        self.assertEqual(doctor.published_ports("0.0.0.0:4317-4318->4317-4318/tcp, [::]:9090->9090/tcp"),
                         {4317, 4318, 9090})

    def test_low_memory_and_wsl_hints(self):
        with tempfile.TemporaryDirectory() as d:
            _, code, lines, _ = self.doctor({"docker info": (0, "29 4 x")}, mem=6000, wsl=True, ws=Path(d))
        self.assertEqual(code, 0)
        self.assertTrue(any(l.startswith("WARN  memory: 6000 MB (host)") and ".wslconfig" in l for l in lines))
        self.assertIn("PASS  WSL2 detected", lines)
        self.assertTrue(any("is not a workspace" in l for l in lines))

    def test_cli_exit_code(self):
        with mock.patch.object(doctor, "main", return_value=1), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["doctor"]), 1)


class InitTest(unittest.TestCase):
    def test_init_writes_a_workspace(self):
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d) / "ws"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["init", str(ws)]), 0)
            for rel in ("compose.yaml", ".env", "management/prometheus/prometheus.yml",
                        "management/ejabberd/Dockerfile", "scenarios/example.yaml",
                        "scenarios/templates/byoa.yaml", "results/.gitkeep", "README.md", ".gitignore"):
                self.assertTrue((ws / rel).exists(), rel)
            self.assertFalse(list(ws.glob("scenarios/dash-check*")))
            self.assertEqual(stat.S_IMODE((ws / ".env").stat().st_mode), 0o600)
            active = [l for l in (ws / ".env").read_text().splitlines() if l and not l.startswith("#")]
            self.assertFalse([l for l in active if "change-me" in l])
            self.assertTrue(any(l.startswith("XMPP_AGENTS=macon_agent:") and len(l) > 30 for l in active))
            compose = yaml.safe_load((ws / "compose.yaml").read_text())
            self.assertEqual(compose["name"], "macon")
            self.assertEqual(set(compose["services"]),
                             {"ejabberd", "otel-collector", "prometheus", "grafana", "loki", "alloy"})
            self.assertNotIn("agent-data", compose["volumes"])
            self.assertFalse([k for k in compose if k.startswith("x-")])
            # a second init writes nothing
            before = (ws / ".env").read_text()
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                self.assertEqual(cli.main(["init", str(ws)]), 1)
            self.assertIn("would overwrite", err.getvalue())
            self.assertEqual((ws / ".env").read_text(), before)

    def test_init_refuses_any_clash_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "README.md").write_text("mine\n")
            with self.assertRaises(workspace.WorkspaceError):
                workspace.init(d, log=lambda *_: None)
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["README.md"])

    def test_env_secrets_are_validated(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "e"
            src.write_text("A=change-me\n# B=change-me\n")
            self.assertEqual(workspace.env_text(src, token=lambda: "s3cr3t"), "A=s3cr3t\n# B=change-me\n")
            with self.assertRaises(workspace.WorkspaceError):
                workspace.env_text(src, token=lambda: "")

    def test_scenarios_of_a_new_workspace_validate(self):
        with tempfile.TemporaryDirectory() as d:
            ws = workspace.init(Path(d) / "ws", log=lambda *_: None)
            with mock.patch.dict(os.environ, {"MACON_HOME": str(ws)}), redirect_stdout(io.StringIO()):
                for f in sorted((ws / "scenarios").glob("*.yaml")):
                    self.assertEqual(cli.main(["validate", str(f)]), 0, f)


class StackTest(unittest.TestCase):
    def stack(self, ws, codes=None):
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw.get("cwd")))
            return FakeProc((codes or {}).get(" ".join(cmd[2:4]), 0))
        return workspace.Stack(ws, run=run, log=lambda *_: None, sleep=lambda s: None), calls

    def test_up_down_management_only(self):
        with tempfile.TemporaryDirectory() as d:
            ws = workspace.init(Path(d) / "ws", log=lambda *_: None)
            st, calls = self.stack(ws)
            st.up(None, cluster=False)
            cmds = [c for c, _ in calls]
            self.assertEqual(cmds[0], ["docker", "compose", "up", "-d"])
            self.assertTrue(all(cwd == ws for _, cwd in calls))
            regs = [c for c in cmds if "register" in c]
            self.assertEqual([c[7] for c in regs], ["admin", "macon_agent"])
            self.assertNotIn("change-me", [c[9] for c in regs])
            calls.clear()
            st.down(None, cluster=False)
            self.assertEqual(calls[-1][0], ["docker", "compose", "--profile", "agent", "--profile", "mas", "down"])

    def test_up_with_cluster_calls_the_backend(self):
        with tempfile.TemporaryDirectory() as d:
            ws = workspace.init(Path(d) / "ws", log=lambda *_: None)
            st, _ = self.stack(ws)
            be = types.SimpleNamespace(up=mock.Mock(return_value="kc"), down=mock.Mock())
            with mock.patch("macon.infra.of", return_value=be):
                st.up({"infra": {"backend": "k3d"}}, yes=True)
                st.down({"infra": {"backend": "k3d"}})
            self.assertTrue(be.up.call_args.kwargs["yes"])
            be.down.assert_called_once()

    def test_no_workspace(self):
        with tempfile.TemporaryDirectory() as d:
            st, calls = self.stack(Path(d))
            with self.assertRaises(workspace.WorkspaceError):
                st.up(None, cluster=False)
            self.assertEqual(calls, [])

    def test_cli_defaults_to_the_makefile_counts(self):
        captured = {}

        class FakeStack:
            def up(self, sc, yes=False, cluster=True):
                captured["sc"], captured["yes"] = sc, yes
        with mock.patch.object(workspace, "Stack", FakeStack):
            self.assertEqual(cli.main(["stack", "up"]), 0)
        self.assertEqual([n["name"] for n in captured["sc"]["nodes"]], ["edge-1", "fog-1", "cloud-1"])
        self.assertFalse(captured["yes"])


if __name__ == "__main__":
    unittest.main()
