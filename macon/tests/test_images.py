"""Unit tests of macon/images.py: lock file, scenario `images:` block, references per
source, the wiring into the renderers, `images lock` and `images push` (no docker).

  python3 -m unittest discover -s macon/tests -t .
"""
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from macon import agents, images, scenario as scenario_mod, workloads
from macon.apps import common, container, qos_app, ubench
from macon.apps.common import RenderError
from macon.infra import incluster
from macon.tests.test_apps import app, objs, scenario

D1 = "sha256:" + "a" * 64
D2 = "sha256:" + "b" * 64
LOCK = {
    "agent": {"repository": "ghcr.io/o/macon-agent", "tag": "", "digest": "", "local": "macon-agent:dev",
              "context": "agent"},
    "netprobe": {"repository": "ghcr.io/o/macon-netprobe", "tag": "v1", "digest": D1, "local": "netprobe:dev",
                 "context": "tools/netprobe"},
}
HELLO = "apps/examples/hello.yaml"


def stderr_of(fn, *a, **k):
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        out = fn(*a, **k)
    return out, err.getvalue()


def registry(sc, reg="ghcr.io/o"):
    return dict(sc, images={"source": "registry", "registry": reg})


def local(sc):
    return dict(sc, images={"source": "local"})


def raw_scenario(**extra):
    return dict({"name": "t", "topology": {"fogs": {"fog-1": {"edges": 1}}, "clouds": 1}}, **extra)


class Lock(unittest.TestCase):
    def setUp(self):
        images._warned.clear()

    def test_repo_lock_is_valid_and_digests_empty_until_published(self):
        lock = images.load_lock()
        self.assertEqual(set(lock), {"agent", "netprobe", "qos-app", "ubench", "hello", "onco-pipeline"})
        for name, e in lock.items():
            self.assertEqual(e["repository"], f"ghcr.io/marcolo-30/macon-{name}")
            self.assertTrue((images.REPO / e["context"]).is_dir(), name)
            df = images.REPO / (e.get("dockerfile") or f"{e['context']}/Dockerfile")
            self.assertTrue(df.is_file(), name)
        self.assertEqual(images.default_registry(lock), "ghcr.io/marcolo-30")

    def test_workflow_matrix_matches_lock(self):
        wf = yaml.safe_load((images.REPO / ".github" / "workflows" / "images.yml").read_text())
        matrix = wf["jobs"]["build"]["strategy"]["matrix"]["include"]
        lock = images.load_lock()
        self.assertEqual({m["name"] for m in matrix}, set(lock))
        for m in matrix:
            e = lock[m["name"]]
            self.assertEqual(m["context"], e["context"])
            self.assertEqual(m["dockerfile"], e.get("dockerfile") or f"{e['context']}/Dockerfile")
        self.assertIn("linux/arm64", json.dumps(wf))

    def test_bad_locks(self):
        good = copy.deepcopy(LOCK)
        self.assertEqual(images.parse_lock(good)["netprobe"]["digest"], D1)
        for mutate, msg in [
            (lambda d: d["agent"].update(digest="sha256:123"), "digest"),
            (lambda d: d["agent"].update(repository="GHCR.io/X"), "repository"),
            (lambda d: d["agent"].pop("local"), "local"),
            (lambda d: d["agent"].update(extra=1), "unknown keys"),
            (lambda d: d["agent"].update(tag="bad tag"), "tag"),
            (lambda d: d.update({"Bad": d.pop("agent")}), "names"),
        ]:
            d = copy.deepcopy(LOCK)
            mutate(d)
            with self.assertRaisesRegex(images.ImagesError, msg):
                images.parse_lock(d)
        with self.assertRaises(images.ImagesError):
            images.parse_lock(None)


class Refs(unittest.TestCase):
    def setUp(self):
        images._warned.clear()
        self.s = scenario()

    def test_local(self):
        sc = local(self.s)
        self.assertEqual(images.ref("agent", sc, lock=LOCK), "macon-agent:dev")
        self.assertEqual(images.pull_policy("agent", sc), "IfNotPresent")
        self.assertEqual(images.pull_policy("netprobe", sc), "Never")
        # a scenario without the key (older scenario.json) is local
        self.assertEqual(images.source(self.s), "local")

    def test_registry_digest(self):
        sc = registry(self.s)
        r, err = stderr_of(images.ref, "netprobe", sc, lock=LOCK)
        self.assertEqual(r, f"ghcr.io/o/macon-netprobe@{D1}")
        self.assertEqual(err, "")
        self.assertEqual(images.pull_policy("netprobe", sc), "IfNotPresent")

    def test_registry_mirror_keeps_digest(self):
        r = images.ref("netprobe", registry(self.s, "registry.lab:5000/macon"), lock=LOCK)
        self.assertEqual(r, f"registry.lab:5000/macon/macon-netprobe@{D1}")

    def test_empty_digest_warns_once_and_uses_tag(self):
        sc = registry(self.s)
        r, err = stderr_of(images.ref, "agent", sc, lock=LOCK)
        self.assertEqual(r, "ghcr.io/o/macon-agent:latest")
        self.assertIn("no digest", err)
        _, err2 = stderr_of(images.ref, "agent", sc, lock=LOCK)
        self.assertEqual(err2, "")
        lk = copy.deepcopy(LOCK)
        lk["agent"]["tag"] = "v0.10.0"
        r, _ = stderr_of(images.ref, "agent", sc, lock=lk)
        self.assertEqual(r, "ghcr.io/o/macon-agent:v0.10.0")

    def test_override_and_unknown(self):
        self.assertEqual(images.ref("agent", registry(self.s), override="x/y@" + D2, lock=LOCK), "x/y@" + D2)
        with self.assertRaisesRegex(images.ImagesError, "unknown image"):
            images.ref("nope", self.s, lock=LOCK)

    def test_ensure_local_builds_and_imports_into_the_scenario_cluster(self):
        calls = []
        sc = dict(local(self.s), infra={"backend": "k3d", "cluster_name": "c2"})
        built = images.ensure(sc, ["netprobe"], log=lambda *_: None, runner=calls.append, lock=LOCK)
        self.assertEqual(built, ["netprobe"])
        self.assertEqual(calls, [["docker", "build", "-t", "netprobe:dev", str(images.REPO / "tools/netprobe")],
                                 ["k3d", "image", "import", "netprobe:dev", "-c", "c2"]])

    def test_ensure_registry_builds_nothing(self):
        calls, logs = [], []
        built = images.ensure(registry(self.s), ["netprobe"], log=logs.append, runner=calls.append, lock=LOCK)
        self.assertEqual((built, calls), ([], []))
        self.assertIn(f"macon-netprobe@{D1}", logs[0])


class ScenarioBlock(unittest.TestCase):
    def setUp(self):
        images._warned.clear()

    def resolve(self, **extra):
        return scenario_mod.resolve(raw_scenario(**extra), "t.yaml")

    def test_defaults_per_backend(self):
        self.assertEqual(self.resolve()["images"], {"source": "local"})
        self.assertEqual(images.resolve_block(None, "existing"),
                         {"source": "registry", "registry": "ghcr.io/marcolo-30"})

    def test_registry_on_k3d(self):
        s = self.resolve(images={"source": "registry"})
        self.assertEqual(s["images"], {"source": "registry", "registry": "ghcr.io/marcolo-30"})
        s = self.resolve(images={"source": "registry", "registry": "registry.lab:5000/me/"})
        self.assertEqual(s["images"]["registry"], "registry.lab:5000/me")

    def test_errors(self):
        for block, msg in [({"source": "cloud"}, "local' or 'registry"),
                           ({"source": "registry", "registry": "https://ghcr.io/x"}, "no scheme"),
                           ({"source": "local", "registry": "ghcr.io/x"}, "only applies"),
                           ({"sources": "local"}, "unknown key"),
                           ("registry", "expected a mapping")]:
            with self.assertRaisesRegex(scenario_mod.ScenarioError, msg):
                self.resolve(images=block)

    def test_local_needs_k3d(self):
        with self.assertRaisesRegex(images.ImagesError, "needs backend k3d"):
            images.resolve_block({"source": "local"}, "existing")


class Wiring(unittest.TestCase):
    """Every renderer takes its image and pull policy from macon/images.py."""

    def setUp(self):
        images._warned.clear()
        self.s = scenario()
        self.lock = mock.patch.object(images, "load_lock", return_value=copy.deepcopy(LOCK))

    def test_netprobe(self):
        def probe(sc):
            ds = [d for d in incluster.netprobe_docs(sc) if d.get("kind") == "DaemonSet"][0]
            c = ds["spec"]["template"]["spec"]["containers"][0]
            return c["image"], c["imagePullPolicy"]
        self.assertEqual(probe(local(self.s)), ("netprobe:dev", "Never"))
        with self.lock:
            self.assertEqual(probe(registry(self.s)), (f"ghcr.io/o/macon-netprobe@{D1}", "IfNotPresent"))

    def test_agent(self):
        from macon.tests import test_agents
        sc = test_agents.SCENARIO

        def agent_image(scn):
            docs = [json.loads(d) for d in agents.render(scn, "reactive", "r1", passwords=test_agents.PASSWORDS
                                                         if hasattr(test_agents, "PASSWORDS") else None,
                                                         register=False)]
            dep = [d for d in docs if d["kind"] == "Deployment"][0]
            c = dep["spec"]["template"]["spec"]["containers"][0]
            return c["image"], c["imagePullPolicy"]
        self.assertEqual(agent_image(sc), ("macon-agent:dev", "IfNotPresent"))
        with self.lock:
            img, pull = stderr_of(agent_image, registry(sc))[0]
        self.assertEqual((img, pull), ("ghcr.io/o/macon-agent:latest", "IfNotPresent"))

    def test_qos_app_and_ubench(self):
        def first_container(docs):
            dep = [o for o in objs(docs) if o["kind"] == "Deployment"][0]
            return dep["spec"]["template"]["spec"]["containers"][0]
        lk = copy.deepcopy(LOCK)
        lk["qos-app"] = dict(LOCK["netprobe"], repository="ghcr.io/o/macon-qos-app", local="qos-app:dev")
        lk["ubench"] = dict(LOCK["netprobe"], repository="ghcr.io/o/macon-ubench", local="ubench:dev")
        q = app("q", "qos-app")
        u = app("u", "ubench", spec="apps/ubench/examples/chain-3.yaml")
        c = first_container(qos_app.render(q, local(self.s)))
        self.assertEqual((c["image"], c["imagePullPolicy"]), ("qos-app:dev", "Never"))
        with mock.patch.object(images, "load_lock", return_value=lk):
            c = first_container(qos_app.render(q, registry(self.s)))
            self.assertEqual((c["image"], c["imagePullPolicy"]), (f"ghcr.io/o/macon-qos-app@{D1}", "IfNotPresent"))
            c = first_container(ubench.render(u, registry(self.s)))
            self.assertEqual(c["image"], f"ghcr.io/o/macon-ubench@{D1}")
            q2 = app("q", "qos-app", params={"image": "me/q@" + D2})
            self.assertEqual(first_container(qos_app.render(q2, registry(self.s)))["image"], "me/q@" + D2)

    def test_build_with_scenario_goes_through_ensure(self):
        with mock.patch.object(images, "ensure", return_value=[]) as ens:
            qos_app.build(scenario=registry(self.s))
            ubench.build(scenario=local(self.s))
        self.assertEqual([c.args[1] for c in ens.call_args_list], [["qos-app"], ["ubench"]])

    def test_workloads_image_step_unchanged(self):
        w = workloads.Workloads(cluster="c9", kubeconfig="/nonexistent")
        self.assertEqual(w.commands("image"), [
            ["docker", "build", "-t", "qos-app:dev", str(images.REPO / "apps/qos-app")],
            ["k3d", "image", "import", "qos-app:dev", "-c", "c9"]])


class ContainerApps(unittest.TestCase):
    def setUp(self):
        images._warned.clear()
        self.s = scenario()
        self.tmp = tempfile.TemporaryDirectory()
        self.lock_path = Path(self.tmp.name) / "hello.lock.yaml"
        self.app = app("hello", "container", spec=HELLO)

    def tearDown(self):
        self.tmp.cleanup()

    def images_of(self, sc):
        deps = [o for o in objs(container.render(self.app, sc)) if o["kind"] == "Deployment"]
        return {d["metadata"]["name"]: (d["spec"]["template"]["spec"]["containers"][0]["image"],
                                        d["spec"]["template"]["spec"]["containers"][0]["imagePullPolicy"])
                for d in deps}

    def test_lock_path(self):
        self.assertEqual(images.app_lock_path(self.app, self.s), images.REPO / "apps/examples/hello.lock.yaml")
        inline = app("x", "container", spec={"components": {}})
        self.assertEqual(images.app_lock_path(inline, self.s), Path("/x/t.lock.yaml"))

    def test_local_unchanged(self):
        self.assertEqual(self.images_of(local(self.s)), {"front": ("hello:dev", "Never"),
                                                         "back": ("hello:dev", "Never")})

    def test_registry_without_lock_says_what_to_run(self):
        with mock.patch.object(images, "app_lock_path", return_value=self.lock_path):
            with self.assertRaisesRegex(RenderError, "macon images push"):
                self.images_of(registry(self.s))

    def test_registry_with_lock(self):
        self.lock_path.write_text(yaml.safe_dump({"images": {"hello:dev": {
            "repository": "ghcr.io/me/hello", "tag": "abc", "digest": D2}}}))
        with mock.patch.object(images, "app_lock_path", return_value=self.lock_path):
            self.assertEqual(self.images_of(registry(self.s))["back"], (f"ghcr.io/me/hello@{D2}", "IfNotPresent"))
            calls = []
            with mock.patch.object(common, "run", side_effect=calls.append), \
                    contextlib.redirect_stdout(io.StringIO()):
                container.build_app(self.app, registry(self.s))
            self.assertEqual(calls, [])                         # registry: nothing built

    def test_bad_app_lock(self):
        self.lock_path.write_text(yaml.safe_dump({"images": {"hello:dev": {"repository": "r", "digest": "x"}}}))
        with self.assertRaisesRegex(images.ImagesError, "digest"):
            images.load_app_lock(self.lock_path)

    def test_push_writes_lock_with_buildx_digest(self):
        sc = dict(registry(self.s), apps=[self.app])
        calls = []

        def fake(cmd):
            calls.append(cmd)
            meta = cmd[cmd.index("--metadata-file") + 1]
            with open(meta, "w", encoding="utf-8") as f:
                json.dump({"containerimage.digest": D1}, f)
        with mock.patch.object(images, "app_lock_path", return_value=self.lock_path):
            out = images.push(sc, "ghcr.io/me/", platforms="linux/arm64", tag="t1", log=lambda *_: None,
                              runner=fake)
            self.assertEqual(len(calls), 1)                     # front and back share hello:dev
            cmd = calls[0]
            self.assertEqual(cmd[:6], ["docker", "buildx", "build", "--platform", "linux/arm64", "--push"])
            self.assertIn("ghcr.io/me/hello:t1", cmd)
            self.assertEqual(out[self.lock_path]["hello:dev"]["digest"], D1)
            self.assertEqual(images.load_app_lock(self.lock_path)["hello:dev"]["repository"], "ghcr.io/me/hello")
            self.assertEqual(self.images_of(registry(self.s))["front"][0], f"ghcr.io/me/hello@{D1}")

    def test_push_without_digest_writes_nothing(self):
        sc = dict(registry(self.s), apps=[self.app])
        with mock.patch.object(images, "app_lock_path", return_value=self.lock_path):
            with self.assertRaisesRegex(images.ImagesError, "no digest"):
                images.push(sc, "ghcr.io/me", tag="t", log=lambda *_: None, runner=lambda cmd: None)
        self.assertFalse(self.lock_path.exists())


class LockCommand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "images.lock.yaml"
        self.path.write_text(images.LOCK.read_text())

    def tearDown(self):
        self.tmp.cleanup()

    def test_fills_tag_and_digest_keeping_comments(self):
        seen = []

        def fake(cmd):
            seen.append(cmd)
            return mock.Mock(stdout=json.dumps({"mediaType": "index", "digest": D1}))
        before = self.path.read_text()
        images.lock("v0.10.0", path=self.path, log=lambda *_: None, runner=fake)
        after = self.path.read_text()
        self.assertEqual(len(seen), len(images.load_lock()))
        self.assertEqual(seen[0][:4], ["docker", "buildx", "imagetools", "inspect"])
        self.assertIn("ghcr.io/marcolo-30/macon-agent:v0.10.0", seen[0])
        lk = images.load_lock(self.path)
        self.assertTrue(all(e["digest"] == D1 and e["tag"] == "v0.10.0" for e in lk.values()))
        self.assertEqual([l for l in before.splitlines() if l.startswith("#")],
                         [l for l in after.splitlines() if l.startswith("#")])

    def test_any_failure_writes_nothing(self):
        before = self.path.read_text()
        answers = iter([json.dumps({"digest": D1}), "not json"])
        with self.assertRaisesRegex(images.ImagesError, "no digest"):
            images.lock("v1", path=self.path, log=lambda *_: None,
                        runner=lambda cmd: mock.Mock(stdout=next(answers)))
        self.assertEqual(self.path.read_text(), before)

    def test_dry_run_writes_nothing(self):
        before = self.path.read_text()
        images.lock("v1", path=self.path, log=lambda *_: None, dry_run=True,
                    runner=lambda cmd: mock.Mock(stdout=json.dumps({"digest": D2})))
        self.assertEqual(self.path.read_text(), before)

    def test_rewrite_refuses_missing_key(self):
        with self.assertRaisesRegex(images.ImagesError, "found 0 times"):
            images.rewrite_lock_text("agent:\n  repository: x\n", {"agent": {"tag": "t", "digest": D1}})


class Cli(unittest.TestCase):
    def test_list_and_usage(self):
        from macon import cli
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["images", "list"]), 0)
        self.assertIn("netprobe:dev", out.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["images", "lock"]), 2)
        self.assertIn("usage", err.getvalue())


if __name__ == "__main__":
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    unittest.main()
