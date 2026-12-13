"""Leftovers of earlier runs / other scenarios (macon/leftovers.py), on kubectl JSON fixtures."""
import sys
import types
import unittest
from unittest import mock

from macon import leftovers, plugins, runner
from macon.tests.test_runner import FakeKube

SC = {"name": "hetero-n10", "apps": [{"name": "app1", "namespace": "app-app1", "domain": "d1"}]}


def ns(name, scenario=None):
    return {"metadata": {"name": name, "labels": {"macon/scenario": scenario} if scenario else {}}}


def deploy(name, scenario=None):
    return {"metadata": {"name": name, "namespace": "macon-agents",
                         "labels": {"macon/scenario": scenario} if scenario else {}}}


def job(ns_, name, active):
    return {"metadata": {"name": name, "namespace": ns_}, "status": {"active": 1} if active else {"succeeded": 1}}


def pod(ns_, name, reason=None):
    state = {"waiting": {"reason": reason}} if reason else {"running": {}}
    return {"metadata": {"name": name, "namespace": ns_},
            "status": {"containerStatuses": [{"name": "c", "state": state}]}}


def names(items):
    return [(i["kind"], i["name"]) for i in items]


class Analyse(unittest.TestCase):
    def test_clean_cluster(self):
        found = leftovers.analyse(SC, [ns("app-app1", "hetero-n10"), ns("default"), ns("kube-system"),
                                       ns("observability"), ns("macon-agents", "hetero-n10")],
                                  [deploy("agent-d1", "hetero-n10")], [job("app-app1", "k6-load", False)],
                                  [pod("app-app1", "logic-1")])
        self.assertEqual(found, [])

    def test_apps_of_other_scenarios_and_legacy_app(self):
        # what blocked hetero-n10 after cnp-ablation: chain and hello still on edge-1
        found = leftovers.analyse(SC, [ns("app-app1"), ns("app-chain", "cnp-ablation"), ns("app-hello"),
                                       ns("apps")], [], [], [])
        self.assertEqual(names(found), [("Namespace", "app-chain"), ("Namespace", "app-hello"),
                                        ("Namespace", "apps")])
        self.assertIn("cnp-ablation", found[0]["why"])
        self.assertTrue(all(i["removable"] for i in found))

    def test_agents_of_other_scenarios(self):
        found = leftovers.analyse(SC, [], [deploy("agent-d1", "hetero-n10"), deploy("agent-d9", "two-apps"),
                                           deploy("agent-x")], [], [])
        self.assertEqual(names(found), [("Deployment", "agent-d9"), ("Deployment", "agent-x")])

    def test_running_load_job(self):
        found = leftovers.analyse(SC, [], [], [job("app-app1", "k6-load", True),
                                               job("app-app1", "old", False)], [])
        self.assertEqual(names(found), [("Job", "k6-load")])

    def test_crashing_pods_are_reported_not_removed(self):
        found = leftovers.analyse(SC, [], [], [], [pod("macon-agents", "agent-d1-x", "CrashLoopBackOff"),
                                                   pod("app-app1", "web", "ErrImageNeverPull"),
                                                   pod("app-app1", "ok")])
        self.assertEqual(names(found), [("Pod", "agent-d1-x"), ("Pod", "web")])
        self.assertFalse(any(i["removable"] for i in found))

    def test_contents_of_foreign_namespaces_are_not_listed_twice(self):
        found = leftovers.analyse(SC, [ns("app-chain")], [], [job("app-chain", "k6-load", True)],
                                  [pod("app-chain", "x", "CrashLoopBackOff")])
        self.assertEqual(names(found), [("Namespace", "app-chain")])


class Handle(unittest.TestCase):
    def kube(self):
        return FakeKube({}, {"namespaces": [ns("app-app1"), ns("app-chain", "cnp-ablation")],
                             "jobs": [job("app-app1", "k6-load", True)]})

    def test_refuses_without_yes(self):
        k = self.kube()
        with self.assertRaisesRegex(RuntimeError, "--yes"):
            leftovers.handle(SC, k, yes=False, log=lambda *a: None)
        self.assertFalse([c for c in k.calls if c[0] == "delete"])

    def test_removes_with_yes_jobs_first(self):
        k = self.kube()
        leftovers.handle(SC, k, yes=True, log=lambda *a: None)
        self.assertEqual([c for c in k.calls if c[0] == "delete"],
                         [("delete", "job", "k6-load"), ("delete", "Namespace", "app-chain")])


class NamespaceLabels(unittest.TestCase):
    def test_reapplying_the_app_keeps_the_scenario_label(self):
        # the app's own Namespace doc used to replace the labels set by ensure_namespace,
        # so a deployed app no longer said which scenario it belonged to
        m = types.ModuleType("macon.apps.ubench")
        m.render = lambda app, sc: ["kind: Namespace\napiVersion: v1\n"
                                    "metadata: {name: app-app1, labels: {app: app1}}\n"]
        with mock.patch.dict(sys.modules, {"macon.apps.ubench": m}):
            plugins._warned.clear()
            _, docs = runner.app_docs({"name": "app1", "type": "ubench", "domain": "d1"}, SC)
        self.assertEqual(docs[0]["metadata"]["labels"],
                         {"app": "app1", "macon/scenario": "hetero-n10", "macon/app": "app1", "macon/domain": "d1"})



class RepairNeverPull(unittest.TestCase):
    """ErrImageNeverPull of a macon image (deleted by the kubelet on a full disk): import again."""

    def items(self):
        return [{"kind": "Pod", "namespace": "observability", "name": "netprobe-x", "removable": False,
                 "why": "container netprobe: ErrImageNeverPull", "reason": "ErrImageNeverPull",
                 "image": "netprobe:dev"},
                {"kind": "Pod", "namespace": "observability", "name": "netprobe-y", "removable": False,
                 "why": "container netprobe: ErrImageNeverPull", "reason": "ErrImageNeverPull",
                 "image": "netprobe:dev"},
                {"kind": "Pod", "namespace": "app-a", "name": "a-1", "removable": False,
                 "why": "container a: CrashLoopBackOff", "reason": "CrashLoopBackOff", "image": "a:dev"}]

    def setUp(self):
        self.cmds, self.deleted = [], []
        self.kube = mock.Mock()
        self.kube.run.side_effect = lambda args, **kw: self.deleted.append(args[1] + "/" + args[4])
        self.sc = {"infra": {"backend": "k3d", "cluster_name": "continuum"}}

    def test_imports_once_and_recreates_the_pods(self):
        done = leftovers.repair_never_pull(self.items(), self.sc, self.kube, log=lambda *_: None,
                                           run=self.cmds.append, have_image=lambda img: True)
        self.assertEqual([d["name"] for d in done], ["netprobe-x", "netprobe-y"])
        self.assertEqual(self.cmds, [["k3d", "image", "import", "netprobe:dev", "-c", "continuum"]])
        self.assertEqual(self.deleted, ["observability/netprobe-x", "observability/netprobe-y"])

    def test_rebuilds_when_the_host_lost_it_too(self):
        leftovers.repair_never_pull(self.items()[:1], self.sc, self.kube, log=lambda *_: None,
                                    run=self.cmds.append, have_image=lambda img: False)
        self.assertEqual(self.cmds[0][:2], ["docker", "build"])
        self.assertEqual(self.cmds[1][:3], ["k3d", "image", "import"])

    def test_unknown_image_and_other_backends_are_left(self):
        it = dict(self.items()[0], image="someone/else:dev")
        self.assertEqual(leftovers.repair_never_pull([it], self.sc, self.kube, log=lambda *_: None,
                                                     run=self.cmds.append, have_image=lambda img: False), [])
        self.assertEqual(leftovers.repair_never_pull(self.items(), {"infra": {"backend": "existing"}}, self.kube,
                                                     run=self.cmds.append), [])
        self.assertEqual(self.cmds, [])


if __name__ == "__main__":
    unittest.main()
