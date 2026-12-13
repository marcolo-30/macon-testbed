"""Bring-your-own-cluster backend with a fake kubectl (no cluster needed)."""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

from macon import scenario
from macon.infra import existing

SCENARIO = {"name": "byoc", "topology": {"fogs": {"fog-1": {"edges": 2}}, "clouds": 1}}
ORDER = ["edge-1", "edge-2", "fog-1", "cloud-1"]


def node(name, labels=None, ip="10.0.0.1", cpus="4", ready=True, annotations=None):
    return {"metadata": {"name": name, "labels": dict(labels or {}), "annotations": dict(annotations or {})},
            "status": {"addresses": [{"type": "InternalIP", "address": ip}], "capacity": {"cpu": cpus},
                       "conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}


def labelled(name, logical, tier, parent=None, profile=None, ip="10.0.0.1", cpus="4"):
    lab = {"continuum/name": logical, "continuum/tier": tier,
           "continuum/profile": profile or {"edge": "rpi", "fog": "gateway", "cloud": "vm"}[tier]}
    if parent:
        lab["continuum/parent"] = parent
    return node(name, lab, ip=ip, cpus=cpus)


class P:
    def __init__(self, rc=0, out=""):
        self.returncode, self.stdout, self.stderr = rc, out, ""


class FakeKube:
    """Answers get nodes / get ds; records label, annotate, apply, delete. Applies labels to its nodes."""

    def __init__(self, nodes, reachable=True, netem=False):
        self.nodes, self._reachable, self.netem = nodes, reachable, netem
        self.calls, self.applied, self.deleted = [], [], []
        self.dry_run = False

    def reachable(self):
        return self._reachable

    def _find(self, name):
        return next(n for n in self.nodes if n["metadata"]["name"] == name)

    def run(self, args, input=None, check=True, capture=True):
        self.calls.append(list(args))
        if args[:2] == ["get", "nodes"]:
            return P(out=json.dumps({"items": self.nodes}))
        if args[:1] == ["-n"] and args[2:4] == ["get", "ds"]:
            return P(0 if self.netem else 1)
        if args[:2] in (["label", "node"], ["annotate", "node"]):
            meta = self._find(args[2])["metadata"]
            field = "labels" if args[0] == "label" else "annotations"
            for kv in args[3:]:
                if kv == "--overwrite":
                    continue
                if kv.endswith("-"):
                    meta[field].pop(kv[:-1], None)
                else:
                    k, v = kv.split("=", 1)
                    meta[field][k] = v
            return P()
        if args[:2] == ["delete", "namespace"]:
            self.netem = False
        return P()

    def apply(self, docs):
        self.applied += docs

    def delete(self, docs, wait=True):
        self.deleted += docs


def matching_cluster():
    return [node("cp", {"node-role.kubernetes.io/control-plane": "true"}, ip="10.0.0.2"),
            labelled("pi-1", "edge-1", "edge", "fog-1", ip="10.0.1.1", cpus="1"),
            labelled("pi-2", "edge-2", "edge", "fog-1", ip="10.0.1.2", cpus="1"),
            labelled("nuc", "fog-1", "fog", ip="10.0.1.3", cpus="2"),
            labelled("vm", "cloud-1", "cloud", ip="10.0.1.4", cpus="4")]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.kubeconfig = os.path.join(self.tmp.name, "kubeconfig")
        with open(self.kubeconfig, "w") as f:
            f.write("not read by the backend\n")
        self.inc = types.ModuleType("macon.infra.incluster")
        self.inc.calls = []
        self.inc.apply = lambda sc, kube, collector_endpoint, log=print: self.inc.calls.append(
            ("apply", collector_endpoint))
        patcher = mock.patch.dict(sys.modules, {"macon.infra.incluster": self.inc})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        self.log = []

    def sc(self, **infra):
        sc = scenario.resolve(dict(SCENARIO), "byoc.yaml")
        sc["infra"] = dict({"backend": "existing", "kubeconfig": self.kubeconfig, "collector": "10.0.0.9:4317",
                            "prometheus_url": "http://10.0.0.9:9090/"}, **infra)
        return sc


class ConfigTest(Base):
    def test_defaults_and_normalisation(self):
        cfg = existing.config(self.sc())
        self.assertEqual(cfg["prometheus_url"], "http://10.0.0.9:9090")
        self.assertFalse(cfg["label_nodes"])
        self.assertFalse(cfg["emulate_latency"])
        self.assertEqual(existing.endpoints(self.sc())["mgmt_host"], "10.0.0.9")

    def test_errors(self):
        bad = [
            ({"backend": "k3d"}, "infra.backend"),
            ({"collector": "10.0.0.9"}, "infra.collector"),
            ({"prometheus_url": "10.0.0.9:9090"}, "infra.prometheus_url"),
            ({"typo": 1}, "unknown key"),
            ({"label_nodes": "yes"}, "infra.label_nodes"),
            ({"nodes": {"edge-1": "pi-1"}}, "only used with label_nodes"),
            ({"label_nodes": True}, "needs the mapping"),
            ({"label_nodes": True, "nodes": {"edge-1": "a"}}, "no Kubernetes node for"),
            ({"label_nodes": True, "nodes": dict({n: n for n in ORDER}, **{"edge-9": "x"})}, "unknown logical"),
            ({"label_nodes": True, "nodes": dict({n: n for n in ORDER}, **{"edge-2": "edge-1"})}, "both map"),
        ]
        for infra, msg in bad:
            with self.subTest(infra=infra):
                with self.assertRaisesRegex(existing.InfraError, msg):
                    existing.config(self.sc(**infra))

    def test_kubeconfig_tilde(self):
        sc = self.sc(kubeconfig="~/k.yaml")
        self.assertEqual(existing.config(sc)["kubeconfig"], os.path.expanduser("~/k.yaml"))


class UpTest(Base):
    def test_matching_cluster_applies_measurement_layer_only(self):
        kube = FakeKube(matching_cluster())
        path = existing.up(self.sc(), log=self.log.append, kube=kube)
        self.assertEqual(path, self.kubeconfig)
        self.assertEqual(self.inc.calls, [("apply", "10.0.0.9:4317")])
        self.assertFalse([c for c in kube.calls if c[0] in ("label", "annotate", "taint")])
        self.assertEqual(kube.applied, [])           # no netem

    def test_missing_label_is_an_error(self):
        nodes = matching_cluster()
        nodes[1]["metadata"]["labels"] = {}
        with self.assertRaisesRegex(existing.InfraError, "continuum/name=edge-1"):
            existing.up(self.sc(), log=self.log.append, kube=FakeKube(nodes))
        self.assertEqual(self.inc.calls, [])

    def test_tier_and_parent_mismatch(self):
        nodes = matching_cluster()
        nodes[2]["metadata"]["labels"]["continuum/parent"] = "fog-2"
        nodes[3]["metadata"]["labels"]["continuum/tier"] = "cloud"
        with self.assertRaises(existing.InfraError) as e:
            existing.up(self.sc(), log=self.log.append, kube=FakeKube(nodes))
        self.assertIn("edge-2 (pi-2): label continuum/parent=fog-2, scenario fog-1", str(e.exception))
        self.assertIn("fog-1 (nuc): label continuum/tier=cloud, scenario fog", str(e.exception))

    def test_duplicate_name(self):
        nodes = matching_cluster() + [labelled("pi-3", "edge-1", "edge", "fog-1")]
        with self.assertRaisesRegex(existing.InfraError, "several nodes"):
            existing.up(self.sc(), log=self.log.append, kube=FakeKube(nodes))

    def test_cpu_and_profile_are_warnings(self):
        nodes = matching_cluster()
        nodes[1]["status"]["capacity"]["cpu"] = "4"
        nodes[4]["metadata"]["labels"]["continuum/profile"] = "big"
        existing.up(self.sc(), log=self.log.append, kube=FakeKube(nodes))
        text = "\n".join(self.log)
        self.assertIn("edge-1 (pi-1): node has 4 CPUs, scenario says 1", text)
        self.assertIn("cloud-1 (vm): continuum/profile=big", text)

    def test_unreachable(self):
        with self.assertRaisesRegex(RuntimeError, "does not answer"):
            existing.up(self.sc(), log=self.log.append, kube=FakeKube([], reachable=False))

    def test_missing_kubeconfig(self):
        with self.assertRaisesRegex(existing.InfraError, "not found"):
            existing.up(self.sc(kubeconfig="/nonexistent/k"), log=self.log.append, kube=FakeKube([]))


class LabelTest(Base):
    def cluster(self):
        return [node("cp", {"node-role.kubernetes.io/control-plane": "true"}),
                node("a", ip="10.0.1.1", cpus="1"), node("b", ip="10.0.1.2", cpus="1"),
                node("c", {"continuum/parent": "stale"}, ip="10.0.1.3", cpus="2"),
                node("d", {"continuum/name": "cloud-1", "continuum/tier": "cloud", "continuum/profile": "vm",
                           "continuum/type": "real", "team": "x"}, ip="10.0.1.4"),
                node("other", {"role": "spare"})]

    def mapping(self):
        return {"edge-1": "a", "edge-2": "b", "fog-1": "c", "cloud-1": "d"}

    def test_needs_yes(self):
        kube = FakeKube(self.cluster())
        with self.assertRaisesRegex(RuntimeError, "--yes"):
            existing.up(self.sc(label_nodes=True, nodes=self.mapping()), log=self.log.append, kube=kube)
        self.assertFalse([c for c in kube.calls if c[0] == "label"])
        self.assertEqual(self.inc.calls, [])

    def test_labels_only_mapped_nodes_and_down_removes_only_added(self):
        kube = FakeKube(self.cluster())
        sc = self.sc(label_nodes=True, nodes=self.mapping())
        existing.up(sc, yes=True, log=self.log.append, kube=kube)
        labels = {n["metadata"]["name"]: n["metadata"]["labels"] for n in kube.nodes}
        self.assertEqual(labels["a"], {"continuum/name": "edge-1", "continuum/tier": "edge",
                                       "continuum/profile": "rpi", "continuum/type": "real",
                                       "continuum/parent": "fog-1"})
        self.assertNotIn("continuum/parent", labels["c"])          # fogs have no parent
        self.assertEqual(labels["other"], {"role": "spare"})
        self.assertEqual(labels["cp"], {"node-role.kubernetes.io/control-plane": "true"})
        self.assertFalse([c for c in kube.calls if c[:2] == ["label", "node"] and c[2] in ("d", "other", "cp")])
        self.assertFalse([c for c in kube.calls if "taint" in c])
        self.assertEqual(self.inc.calls, [("apply", "10.0.0.9:4317")])
        # a second up changes nothing
        n_calls = len(kube.calls)
        existing.up(sc, log=self.log.append, kube=kube)
        self.assertFalse([c for c in kube.calls[n_calls:] if c[0] == "label"])
        # down: the added labels go, the user's labels stay
        existing.down(sc, log=self.log.append, kube=kube)
        labels = {n["metadata"]["name"]: n["metadata"]["labels"] for n in kube.nodes}
        self.assertEqual(labels["a"], {})
        self.assertEqual(labels["c"], {})
        self.assertEqual(labels["d"]["continuum/name"], "cloud-1")   # was already there
        self.assertEqual(labels["d"]["team"], "x")
        self.assertFalse(any(existing.ANNOTATION in n["metadata"]["annotations"] for n in kube.nodes))
        self.assertTrue(kube.deleted)                               # fallback delete of the measurement layer
        self.assertFalse([d for d in kube.deleted if d["kind"] == "Namespace"])

    def test_conflicting_existing_label(self):
        nodes = self.cluster()
        nodes[5]["metadata"]["labels"]["continuum/name"] = "edge-1"
        with self.assertRaisesRegex(existing.InfraError, "other already carries continuum/name=edge-1"):
            existing.up(self.sc(label_nodes=True, nodes=self.mapping()), yes=True, log=self.log.append,
                        kube=FakeKube(nodes))

    def test_unknown_k8s_node(self):
        m = dict(self.mapping(), **{"fog-1": "zzz"})
        with self.assertRaisesRegex(existing.InfraError, "'zzz' not found"):
            existing.up(self.sc(label_nodes=True, nodes=m), yes=True, log=self.log.append,
                        kube=FakeKube(self.cluster()))

    def test_plan_changes_nothing(self):
        kube = FakeKube(self.cluster())
        lines = existing.plan(self.sc(label_nodes=True, nodes=self.mapping()), log=self.log.append, kube=kube)
        self.assertTrue(any(line.startswith("would label a:") for line in lines))
        self.assertTrue(any("continuum/parent-" in line for line in lines if line.startswith("would label c")))
        self.assertFalse([c for c in kube.calls if c[0] in ("label", "annotate")])
        self.assertEqual(kube.applied, [])


class NetemTest(Base):
    def test_specs_follow_link_profiles(self):
        sc = self.sc()
        cluster = existing._cluster_nodes(FakeKube(matching_cluster()))
        node_map = {"edge-1": "pi-1", "edge-2": "pi-2", "fog-1": "nuc", "cloud-1": "vm"}
        specs = existing.netem_specs(sc, node_map, cluster)
        self.assertEqual(sorted(specs), ["nuc", "pi-1", "pi-2", "vm"])
        self.assertEqual(len(specs["pi-1"]), 3)
        prof = sc["topology"]["link_profiles"]["edge-fog-same"]
        half = prof["rtt_ms"] / 2
        half = int(half) if float(half).is_integer() else half
        self.assertIn(f"10.0.1.3:{half}:{prof['jitter_ms']}:{prof['loss_pct']}:{prof['rate_mbit']}", specs["pi-1"])
        self.assertTrue(any(s.startswith("10.0.1.1:") for s in specs["nuc"]))

    def test_up_applies_netem_daemonset(self):
        kube = FakeKube(matching_cluster())
        with self.assertRaisesRegex(RuntimeError, "--yes"):
            existing.up(self.sc(emulate_latency=True), log=self.log.append, kube=kube)
        existing.up(self.sc(emulate_latency=True), yes=True, log=self.log.append, kube=kube)
        kinds = [(d["kind"], d["metadata"]["name"]) for d in kube.applied]
        self.assertIn(("DaemonSet", existing.NETEM_NAME), kinds)
        ds = next(d for d in kube.applied if d["kind"] == "DaemonSet")
        pod = ds["spec"]["template"]["spec"]
        self.assertTrue(pod["hostNetwork"])
        self.assertEqual(pod["containers"][0]["securityContext"], {"capabilities": {"add": ["NET_ADMIN"]}})
        sel = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        self.assertEqual(sel["nodeSelectorTerms"][0]["matchExpressions"][0]["values"], ["nuc", "pi-1", "pi-2", "vm"])
        cm = next(d for d in kube.applied if d["kind"] == "ConfigMap")
        self.assertNotIn("cp", cm["data"])                       # control plane untouched
        # the same input renders the same pod template (no needless rollout)
        again = existing.netem_docs(self.sc(), {k: v.split() for k, v in cm["data"].items() if k != "netem.sh"})
        self.assertEqual(again[2]["spec"]["template"]["metadata"], ds["spec"]["template"]["metadata"])

    def test_up_without_latency_removes_old_netem(self):
        kube = FakeKube(matching_cluster(), netem=True)
        existing.up(self.sc(), log=self.log.append, kube=kube)
        self.assertIn(["delete", "namespace", existing.NETEM_NS, "--ignore-not-found", "--wait=true"], kube.calls)


class StatusTest(Base):
    def test_status(self):
        st = existing.status(self.sc(), log=self.log.append, kube=FakeKube(matching_cluster()))
        self.assertTrue(st["reachable"])
        self.assertEqual(st["nodes"], {"edge-1": "pi-1", "edge-2": "pi-2", "fog-1": "nuc", "cloud-1": "vm"})
        self.assertEqual(st["errors"], [])
        self.assertFalse(st["netem"])

    def test_status_unreachable(self):
        st = existing.status(self.sc(), log=self.log.append, kube=FakeKube([], reachable=False))
        self.assertFalse(st["reachable"])
        self.assertEqual(set(st["nodes"]), set(ORDER))

    def test_down_uses_incluster_delete_when_present(self):
        calls = []
        self.inc.delete = lambda sc, kube, log=print: calls.append("delete")
        kube = FakeKube(matching_cluster())
        existing.down(self.sc(), log=self.log.append, kube=kube)
        self.assertEqual(calls, ["delete"])
        self.assertEqual(kube.deleted, [])
        self.assertFalse([c for c in kube.calls if c[0] == "label"])   # nothing was added, nothing removed


class ClusterKubeTest(unittest.TestCase):
    def test_uses_given_kubeconfig(self):
        k = existing.ClusterKube("/x/kc")
        with mock.patch("macon.infra.existing.subprocess.run", return_value=P(0, "ok")) as run, \
                mock.patch.dict(os.environ, {"KUBECONFIG": "/other"}):
            k.run(["get", "nodes"])
        self.assertEqual(run.call_args[0][0][:3], ["kubectl", "--kubeconfig", "/x/kc"])


if __name__ == "__main__":
    unittest.main()
