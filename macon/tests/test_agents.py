"""macon/agents.py: render on a hand-made scenario (2 domains, one with 2 fogs, 1 cloud).

Stdlib only, no cluster, no ejabberd (passwords given, register=False). From the repo root:
    python3 -m unittest discover -s macon/tests -t .
"""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from macon import agents  # noqa: E402

# Fake app plug-in macon.apps.fake (the real ones are macon/apps/<type>.py).
import macon.apps as _pkg  # noqa: E402  (the real package; only the fake module is injected)
_fake = types.ModuleType("macon.apps.fake")
_fake.agent_conf = lambda app, scenario: {"name": app["name"], "components": {
    "front": {"deployment": f"{app['name']}-front"},
    "worker": {"deployment": f"{app['name']}-worker", "migrable": True, "tiers": ["fog", "cloud"]}}}
_fake.metrics_conf = lambda app, scenario: json.dumps(
    {"app_qos": {"query": f'max(app_qos{{app="{app["name"]}"}})', "type": "scalar"}})
_pkg.fake = _fake
sys.modules["macon.apps.fake"] = _fake


def node(name, tier, parent, domain):
    return {"name": name, "tier": tier, "parent": parent, "domain": domain}


SCENARIO = {
    "name": "tc",
    "nodes": [node("edge-1", "edge", "fog-1", "d1"), node("edge-2", "edge", "fog-2", "d1"),
              node("edge-3", "edge", "fog-3", "d2"), node("fog-1", "fog", None, "d1"),
              node("fog-2", "fog", None, "d1"), node("fog-3", "fog", None, "d2"),
              node("cloud-1", "cloud", None, None)],
    "domains": {"d1": {"fogs": ["fog-1", "fog-2"], "nodes": ["fog-1", "edge-1", "fog-2", "edge-2"]},
                "d2": {"fogs": ["fog-3"], "nodes": ["fog-3", "edge-3"]}},
    "clouds": ["cloud-1"],
    "apps": [{"name": "shop", "type": "fake", "domain": "d1", "namespace": "app-shop"}],
    "agents": {"policy": "qos_cnp", "params": {"qos_min": 0.7}, "cloud_agent": True},
    "arms": ["none", "reactive"],
    "seeds": [1],
}
PASSWORDS = {"agent_d1": "p1", "agent_d2": "p2", "agent_cloud_1": "p3"}


def render(scenario=SCENARIO, arm="reactive", **kw):
    docs = [json.loads(d) for d in agents.render(scenario, arm, "tc-reactive-s1",
                                                 passwords=PASSWORDS, register=False, **kw)]
    return docs


def by_kind(docs, kind):
    return {(d["metadata"].get("namespace"), d["metadata"]["name"]): d
            for d in docs if d["kind"] == kind}


def env_of(dep):
    c = dep["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in c["env"]}


class Render(unittest.TestCase):
    def test_arm_none_has_no_agents(self):
        self.assertEqual(agents.render(SCENARIO, "none", "x"), [])

    def test_unknown_arm(self):
        with self.assertRaises(ValueError):
            render(arm="no-such-policy")

    def test_arm_cloud_has_no_agents(self):
        self.assertEqual(agents.render(SCENARIO, "cloud", "x"), [])

    def test_arm_named_after_a_policy_with_its_model_in_the_configmap(self):
        import base64
        import os
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".pkl", dir=agents.REPO, delete=False) as f:
            f.write(b"model-bytes")
        try:
            rel = os.path.relpath(f.name, agents.REPO)
            sc = {**SCENARIO, "agents": {**SCENARIO["agents"], "params": {"p_min": 0.7},
                                         "arm_params": {"proactive": {"model": rel}}}}
            docs = [d if isinstance(d, dict) else json.loads(d) for d in render(sc, arm="proactive")]
            cm = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "agent-d1-conf")
            pol = json.loads(cm["data"]["policy.conf"])
            self.assertEqual(pol, {"policy": "proactive", "params": {"p_min": 0.7, "model": "/config/model.pkl"}})
            self.assertEqual(base64.b64decode(cm["binaryData"]["model.pkl"]), b"model-bytes")
            cloud = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "agent-cloud-1-conf")
            self.assertNotIn("binaryData", cloud)                     # monitor-only: no policy
        finally:
            os.unlink(f.name)

    def test_one_agent_per_domain_plus_cloud(self):
        deps = by_kind(render(), "Deployment")
        self.assertEqual(sorted(n for _, n in deps),
                         ["agent-cloud-1", "agent-d1", "agent-d2"])
        self.assertTrue(all(ns == "macon-agents" for ns, _ in deps))
        pin = lambda n: deps[("macon-agents", n)]["spec"]["template"]["spec"]["nodeSelector"]
        self.assertEqual(pin("agent-d1"), {"continuum/name": "fog-1"})   # first fog of d1
        self.assertEqual(pin("agent-d2"), {"continuum/name": "fog-3"})
        self.assertEqual(pin("agent-cloud-1"), {"continuum/name": "cloud-1"})

    def test_no_cloud_agent(self):
        scenario = {**SCENARIO, "agents": {**SCENARIO["agents"], "cloud_agent": False}}
        deps = by_kind(render(scenario), "Deployment")
        self.assertEqual(sorted(n for _, n in deps), ["agent-d1", "agent-d2"])

    def test_env(self):
        deps = by_kind(render(), "Deployment")
        d1 = env_of(deps[("macon-agents", "agent-d1")])
        self.assertEqual(d1["AGENT_USER"], "agent_d1")
        self.assertEqual(d1["XMPP_DOMAIN"], "macon.local")
        self.assertEqual(d1["XMPP_SERVER"], "host.k3d.internal")
        self.assertEqual(d1["PROMETHEUS_URL"], "http://host.k3d.internal:9090")
        self.assertEqual(d1["OTLP_ENDPOINT"], "http://host.k3d.internal:4317")
        self.assertEqual(d1["PEERS"], "agent_d2@macon.local,agent_cloud_1@macon.local")
        self.assertEqual(d1["OFFER_NODES"], "fog-1,edge-1,fog-2,edge-2")
        self.assertEqual(d1["APP_NAMESPACE"], "app-shop")
        self.assertEqual((d1["AGENT_NODE"], d1["RUN_ID"], d1["RESULTS_DIR"]),
                         ("fog-1", "tc-reactive-s1", ""))
        self.assertEqual(d1["AGENT_PASSWORD"],
                         {"secretKeyRef": {"name": "macon-agents-xmpp", "key": "agent_d1"}})
        self.assertNotIn("KUBECONFIG", d1)              # in-cluster ServiceAccount
        cloud = env_of(deps[("macon-agents", "agent-cloud-1")])
        self.assertEqual(cloud["AGENT_USER"], "agent_cloud_1")
        self.assertEqual(cloud["OFFER_NODES"], "cloud-1")
        self.assertEqual(cloud["PEERS"], "agent_d1@macon.local,agent_d2@macon.local")
        self.assertEqual(cloud["APP_NAMESPACE"], "macon-agents")

    def test_isolated_arm_keeps_its_domain_but_has_no_peers(self):
        sc = {**SCENARIO, "agents": {**SCENARIO["agents"],
                                     "arm_params": {"reactive": {"dwell": 1}, "reactive-isolated": {"x": 2}}}}
        docs = render(sc, arm="reactive-isolated")
        deps = by_kind(docs, "Deployment")
        self.assertEqual(sorted(n for _, n in deps), ["agent-cloud-1", "agent-d1", "agent-d2"])
        env = lambda n: env_of(deps[("macon-agents", n)])
        # OFFER_NODES set: policy_lib.domain() = its domain only (not the whole cluster)
        self.assertEqual((env("agent-d1")["PEERS"], env("agent-d1")["OFFER_NODES"]), ("", "fog-1,edge-1,fog-2,edge-2"))
        self.assertEqual((env("agent-d2")["PEERS"], env("agent-d2")["OFFER_NODES"]), ("", "fog-3,edge-3"))
        cm = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "agent-d1-conf")
        self.assertEqual(json.loads(cm["data"]["policy.conf"]),
                         {"policy": "qos_cnp", "params": {"qos_min": 0.7, "dwell": 1, "x": 2}})

    def test_central_arm_has_no_contract_net(self):
        deps = by_kind(render(arm="reactive-central"), "Deployment")
        for _, name in deps:
            env = env_of(deps[("macon-agents", name)])
            self.assertEqual((env["PEERS"], env["OFFER_NODES"]), ("", ""))   # domain() = all nodes

    def test_arm_variants(self):
        self.assertEqual(agents.base_arm("proactive-isolated"), "proactive")
        self.assertEqual(agents.base_arm("reactive-central"), "reactive")
        self.assertEqual(agents.base_arm("reactive"), "reactive")
        self.assertTrue(agents.isolated("reactive-isolated") and not agents.central("reactive-isolated"))
        self.assertTrue(agents.central("reactive-central") and not agents.isolated("reactive-central"))

    def test_passwords_only_in_the_secret(self):
        docs = render()
        secret = by_kind(docs, "Secret")[("macon-agents", "macon-agents-xmpp")]
        self.assertEqual(secret["stringData"], PASSWORDS)
        others = json.dumps([d for d in docs if d["kind"] != "Secret"])
        for p in PASSWORDS.values():
            self.assertNotIn(f'"{p}"', others)
        redacted = [json.loads(d) for d in agents.redact(
            agents.render(SCENARIO, "reactive", "x", passwords=PASSWORDS, register=False))]
        self.assertEqual(set(by_kind(redacted, "Secret")[("macon-agents", "macon-agents-xmpp")]
                             ["stringData"].values()), {"<redacted>"})

    def test_missing_password(self):
        with self.assertRaises(ValueError):
            agents.render(SCENARIO, "reactive", "x", passwords={"agent_d1": "p"}, register=False)

    def test_random_passwords_registered(self):
        with mock.patch.object(agents, "register_accounts") as reg:
            docs = [json.loads(d) for d in agents.render(SCENARIO, "reactive", "x")]
        passwords, domain = reg.call_args.args
        self.assertEqual(sorted(passwords), sorted(PASSWORDS))
        self.assertEqual(domain, "macon.local")
        self.assertEqual(by_kind(docs, "Secret")[("macon-agents", "macon-agents-xmpp")]["stringData"],
                         passwords)
        self.assertEqual(len(set(passwords.values())), 3)

    def test_configmaps(self):
        cms = by_kind(render(), "ConfigMap")
        d1 = cms[("macon-agents", "agent-d1-conf")]["data"]
        self.assertEqual(json.loads(d1["policy.conf"]),
                         {"policy": "qos_cnp", "params": {"qos_min": 0.7}})
        self.assertEqual(json.loads(d1["app.conf"])["components"]["worker"]["deployment"], "shop-worker")
        metrics = json.loads(d1["metrics.conf"])
        self.assertEqual(sorted(metrics), ["app_qos", "link_rtt_ms", "node_cpu_cores"])
        # d2 has no app: monitor-only, offers its nodes
        d2 = cms[("macon-agents", "agent-d2-conf")]["data"]
        self.assertEqual(json.loads(d2["app.conf"])["components"], {})
        self.assertIn('continuum_node=~"fog-3|edge-3"', json.loads(d2["metrics.conf"])["node_cpu_cores"]["query"])
        cloud = cms[("macon-agents", "agent-cloud-1-conf")]["data"]
        self.assertEqual(json.loads(cloud["policy.conf"]), {"policy": "", "params": {}})
        self.assertEqual(json.loads(cloud["app.conf"])["components"], {})

    def test_passive_arm(self):
        cms = by_kind(render(arm="passive"), "ConfigMap")
        self.assertEqual(json.loads(cms[("macon-agents", "agent-d1-conf")]["data"]["policy.conf"])["policy"], "")

    def test_rbac_least_privilege(self):
        docs = render()
        crs = by_kind(docs, "ClusterRole")
        self.assertEqual(list(crs), [(None, "macon-agents-tc")])
        rules = crs[(None, "macon-agents-tc")]["rules"]
        self.assertEqual(rules, [{"apiGroups": [""], "resources": ["nodes", "pods"],
                                  "verbs": ["get", "list"]}])
        crb = by_kind(docs, "ClusterRoleBinding")[(None, "macon-agents-tc")]
        self.assertEqual(sorted(s["name"] for s in crb["subjects"]),
                         ["agent-cloud-1", "agent-d1", "agent-d2"])
        roles = by_kind(docs, "Role")
        self.assertEqual(list(roles), [("app-shop", "macon-agent-d1")])   # only the agent with an app
        patch = [r for r in roles[("app-shop", "macon-agent-d1")]["rules"] if "patch" in r["verbs"]]
        self.assertEqual(patch, [{"apiGroups": ["apps"], "resources": ["deployments"],
                                  "resourceNames": ["shop-worker"], "verbs": ["patch"]}])
        rb = by_kind(docs, "RoleBinding")[("app-shop", "macon-agent-d1")]
        self.assertEqual(rb["subjects"], [{"kind": "ServiceAccount", "name": "agent-d1",
                                           "namespace": "macon-agents"}])

    def test_every_object_is_labelled(self):
        for d in render():
            self.assertEqual(d["metadata"]["labels"]["macon/scenario"], "tc")

    def test_pod_hardening_and_image(self):
        dep = by_kind(render(image="macon-agent:tc", image_id="abc"), "Deployment")[
            ("macon-agents", "agent-d1")]
        spec = dep["spec"]["template"]["spec"]
        c = spec["containers"][0]
        self.assertEqual(c["image"], "macon-agent:tc")
        self.assertTrue(c["securityContext"]["readOnlyRootFilesystem"])
        self.assertEqual(spec["serviceAccountName"], "agent-d1")
        self.assertEqual(dep["spec"]["strategy"], {"type": "Recreate"})
        self.assertEqual(dep["spec"]["template"]["metadata"]["annotations"]["macon/image-id"], "abc")

    def test_several_apps_in_a_domain(self):
        """One agent manages both apps of d1: an apps.conf index, one app / metrics
        conf per app, a Role in each app namespace, APPS_CONF set."""
        scenario = {**SCENARIO, "apps": SCENARIO["apps"] + [
            {"name": "blog", "type": "fake", "domain": "d1", "namespace": "app-blog"}],
            "agents": {**SCENARIO["agents"], "per_app": {
                "blog": {"priority": 1, "params": {"qos_min": 0.9}}}}}
        docs = render(scenario)
        deps = by_kind(docs, "Deployment")
        env = env_of(deps[("macon-agents", "agent-d1")])
        self.assertEqual(env["APPS_CONF"], "apps.conf")
        self.assertEqual(env["APP_NAMESPACE"], "app-shop")            # the first app
        self.assertNotIn("APPS_CONF", env_of(deps[("macon-agents", "agent-d2")]))
        d1 = by_kind(docs, "ConfigMap")[("macon-agents", "agent-d1-conf")]["data"]
        self.assertEqual(sorted(d1), ["app-blog.conf", "app-shop.conf", "apps.conf",
                                      "metrics-blog.conf", "metrics-shop.conf", "policy.conf"])
        self.assertEqual(json.loads(d1["apps.conf"]), {"apps": [
            {"name": "shop", "app_conf": "app-shop.conf", "metrics_conf": "metrics-shop.conf",
             "namespace": "app-shop"},
            {"name": "blog", "app_conf": "app-blog.conf", "metrics_conf": "metrics-blog.conf",
             "namespace": "app-blog", "priority": 1, "params": {"qos_min": 0.9}}]})
        self.assertEqual(json.loads(d1["policy.conf"]), {"policy": "qos_cnp", "params": {"qos_min": 0.7}})
        self.assertEqual(json.loads(d1["app-blog.conf"])["components"]["worker"]["deployment"], "blog-worker")
        self.assertIn('app="blog"', json.loads(d1["metrics-blog.conf"])["app_qos"]["query"])
        self.assertEqual(sorted(json.loads(d1["metrics-shop.conf"])), ["app_qos", "link_rtt_ms", "node_cpu_cores"])
        roles = by_kind(docs, "Role")
        self.assertEqual(sorted(roles), [("app-blog", "macon-agent-d1"), ("app-shop", "macon-agent-d1")])
        for ns, dep in (("app-shop", "shop-worker"), ("app-blog", "blog-worker")):
            patch = [r for r in roles[(ns, "macon-agent-d1")]["rules"] if "patch" in r["verbs"]]
            self.assertEqual(patch[0]["resourceNames"], [dep])
            rb = by_kind(docs, "RoleBinding")[(ns, "macon-agent-d1")]
            self.assertEqual(rb["subjects"][0]["name"], "agent-d1")
        self.assertEqual(agents.plan(scenario)[0]["app"]["name"], "shop")
        self.assertEqual([a["name"] for a in agents.plan(scenario)[0]["apps"]], ["shop", "blog"])

    def test_several_apps_one_namespace_one_role(self):
        scenario = {**SCENARIO, "apps": SCENARIO["apps"] + [
            {"name": "blog", "type": "fake", "domain": "d1", "namespace": "app-shop"}]}
        roles = by_kind(render(scenario), "Role")
        self.assertEqual(list(roles), [("app-shop", "macon-agent-d1")])
        patch = [r for r in roles[("app-shop", "macon-agent-d1")]["rules"] if "patch" in r["verbs"]]
        self.assertEqual(patch[0]["resourceNames"], ["blog-worker", "shop-worker"])

    def test_several_apps_passive_arm_has_no_app_params(self):
        scenario = {**SCENARIO, "apps": SCENARIO["apps"] + [
            {"name": "blog", "type": "fake", "domain": "d1", "namespace": "app-blog"}],
            "agents": {**SCENARIO["agents"], "per_app": {"blog": {"params": {"qos_min": 0.9}}}}}
        d1 = by_kind(render(scenario, arm="passive"), "ConfigMap")[("macon-agents", "agent-d1-conf")]["data"]
        self.assertNotIn("params", json.loads(d1["apps.conf"])["apps"][1])
        self.assertEqual(json.loads(d1["policy.conf"]), {"policy": "", "params": {}})

    def test_one_app_per_app_params_go_into_policy_conf(self):
        scenario = {**SCENARIO, "agents": {**SCENARIO["agents"], "per_app": {
            "shop": {"priority": 3, "params": {"sustain": 2}}}}}
        cms = by_kind(render(scenario), "ConfigMap")
        d1 = cms[("macon-agents", "agent-d1-conf")]["data"]
        self.assertEqual(sorted(d1), ["app.conf", "metrics.conf", "policy.conf"])   # layout of one app
        self.assertEqual(json.loads(d1["policy.conf"])["params"], {"qos_min": 0.7, "sustain": 2})

    def test_one_app_layout_unchanged(self):
        docs = render()
        d1 = by_kind(docs, "ConfigMap")[("macon-agents", "agent-d1-conf")]["data"]
        self.assertEqual(sorted(d1), ["app.conf", "metrics.conf", "policy.conf"])
        self.assertNotIn("APPS_CONF", env_of(by_kind(docs, "Deployment")[("macon-agents", "agent-d1")]))

    def test_missing_app_plugin(self):
        scenario = {**SCENARIO, "apps": [{"name": "x", "type": "nope", "domain": "d1",
                                          "namespace": "app-x"}]}
        with self.assertRaises(RuntimeError) as e:
            render(scenario)
        self.assertIn("macon/apps/nope.py", str(e.exception))

    def test_domain_nodes_from_nodes_list(self):
        scenario = {**SCENARIO, "domains": {"d1": {"fogs": ["fog-1", "fog-2"]},
                                            "d2": {"fogs": ["fog-3"]}}}
        deps = by_kind(render(scenario), "Deployment")
        self.assertEqual(env_of(deps[("macon-agents", "agent-d2")])["OFFER_NODES"], "edge-3,fog-3")


class Collect(unittest.TestCase):
    def test_events_split_from_logs(self):
        pods = {"items": [{"metadata": {"name": "agent-d1-x", "creationTimestamp": "2026-12-01T00:00:00Z",
                                        "labels": {"macon/agent": "agent-d1"}},
                           "status": {"containerStatuses": [{"restartCount": 0}]}}]}
        log = "\n".join([
            "Events -> stdout only (MACON_EVENT)",
            'MACON_EVENT {"t": "1", "run_id": "r1", "kind": "agent_started"}',
            'MACON_EVENT {"t": "2", "run_id": "old", "kind": "agent_started"}',
            "[Monitor] node=fog-1",
            'MACON_EVENT {"t": "3", "run_id": "r1", "kind": "cnp_msg"}', ""])

        def fake(args, input=None, check=True):
            out = json.dumps(pods) if "get" in args else log
            return types.SimpleNamespace(stdout=out, returncode=0)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "kubectl", fake):
            counts = agents.collect(SCENARIO, "r1", tmp)
            self.assertEqual(counts, {"agent-d1": 2})
            with open(os.path.join(tmp, "agent-d1", "events.jsonl")) as f:
                kinds = [json.loads(line)["kind"] for line in f]
            self.assertEqual(kinds, ["agent_started", "cnp_msg"])
            with open(os.path.join(tmp, "agent-d1", "agent.log")) as f:
                self.assertIn("[Monitor] node=fog-1", f.read())


class Check(unittest.TestCase):
    @staticmethod
    def pod(agent, phase="Running", restarts=0):
        return {"metadata": {"name": f"{agent}-x", "labels": {"macon/agent": agent}},
                "status": {"phase": phase, "containerStatuses": [{"restartCount": restarts}]}}

    def problems(self, pods, counts, expected=("agent-d1", "agent-d2")):
        def fake(args, input=None, check=True):
            return types.SimpleNamespace(stdout=json.dumps({"items": pods}), returncode=0)
        with mock.patch.object(agents, "kubectl", fake):
            return agents.check(SCENARIO, list(expected), counts)

    def test_healthy(self):
        self.assertEqual(self.problems([self.pod("agent-d1"), self.pod("agent-d2")],
                                       {"agent-d1": 5, "agent-d2": 1}), [])

    def test_no_events_means_never_on_xmpp(self):
        p = self.problems([self.pod("agent-d1"), self.pod("agent-d2")], {"agent-d1": 5, "agent-d2": 0})
        self.assertEqual(len(p), 1)
        self.assertIn("agent-d2: no events", p[0])

    def test_restarted_missing_and_not_running(self):
        p = self.problems([self.pod("agent-d1", phase="Pending", restarts=3)], {"agent-d1": 4})
        self.assertIn("agent-d1: restarted 3 time(s) (see agent-d1/agent.log)", p)
        self.assertIn("agent-d1: pod not running (Pending)", p)
        self.assertIn("agent-d2: no pod", p)

    def test_only_expected_agents_are_checked(self):
        self.assertEqual(self.problems([self.pod("agent-d1"), self.pod("agent-old", restarts=2)],
                                       {"agent-d1": 1}, expected=("agent-d1",)), [])


if __name__ == "__main__":
    unittest.main()
