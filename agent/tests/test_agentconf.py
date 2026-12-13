"""Settings from the environment (agentconf.py): defaults = the testbed, overrides
for a real cluster. Stdlib only. Run from agent/:
    python -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AGENT_DIR)

import agentconf  # noqa: E402

HERE = "/app"                                   # installed (not next to macon/)
CHECKOUT = AGENT_DIR                            # the testbed repo's agent/


class NodeLabels(unittest.TestCase):
    def test_defaults_are_the_testbed_labels(self):
        keys = agentconf.node_label_keys({})
        self.assertEqual(keys, {"name": "continuum/name", "tier": "continuum/tier",
                                "parent": "continuum/parent", "profile": "continuum/profile",
                                "type": "continuum/type"})

    def test_overrides_and_empty_keeps_default(self):
        keys = agentconf.node_label_keys({"NODE_NAME_LABEL": "kubernetes.io/hostname",
                                          "NODE_TIER_LABEL": "topology.example/tier",
                                          "NODE_PARENT_LABEL": ""})
        self.assertEqual(keys["name"], "kubernetes.io/hostname")
        self.assertEqual(keys["tier"], "topology.example/tier")
        self.assertEqual(keys["parent"], "continuum/parent")

    def test_node_from_labels(self):
        keys = agentconf.node_label_keys({})
        labels = {"continuum/name": "edge-1", "continuum/tier": "edge",
                  "continuum/parent": "fog-1", "continuum/profile": "rpi"}
        self.assertEqual(agentconf.node_from_labels(labels, keys),
                         {"name": "edge-1", "tier": "edge", "parent": "fog-1",
                          "profile": "rpi", "type": None})
        self.assertIsNone(agentconf.node_from_labels({"kubernetes.io/hostname": "cp"}, keys))
        self.assertIsNone(agentconf.node_from_labels(None, keys))

    def test_node_from_custom_labels(self):
        keys = agentconf.node_label_keys({"NODE_NAME_LABEL": "kubernetes.io/hostname"})
        info = agentconf.node_from_labels({"kubernetes.io/hostname": "rpi-07"}, keys)
        self.assertEqual(info["name"], "rpi-07")


class KubeAuth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.token = os.path.join(self.tmp.name, "token")
        with open(self.token, "w") as f:
            f.write("x")

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_is_testbed_kubeconfig(self):
        mode, path = agentconf.kube_auth({}, CHECKOUT, token_path=self.token)
        self.assertEqual(mode, "kubeconfig")
        self.assertTrue(path.endswith(os.path.join("infra", ".generated",
                                                   "kubeconfig-continuum.yaml")))

    def test_installed_default_is_user_kubeconfig(self):
        mode, path = agentconf.kube_auth({}, HERE, token_path=self.token)
        self.assertEqual((mode, path), ("kubeconfig", os.path.join(os.path.expanduser("~"), ".kube", "config")))

    def test_kubeconfig_env_wins(self):
        env = {"KUBECONFIG": "/kube/k.yaml", "KUBERNETES_SERVICE_HOST": "10.43.0.1"}
        self.assertEqual(agentconf.kube_auth(env, HERE, token_path=self.token),
                         ("kubeconfig", "/kube/k.yaml"))

    def test_in_cluster_without_kubeconfig(self):
        env = {"KUBERNETES_SERVICE_HOST": "10.43.0.1"}
        self.assertEqual(agentconf.kube_auth(env, HERE, token_path=self.token),
                         ("incluster", None))

    def test_in_cluster_needs_the_token(self):
        env = {"KUBERNETES_SERVICE_HOST": "10.43.0.1"}
        mode, _ = agentconf.kube_auth(env, HERE, token_path=self.token + ".missing")
        self.assertEqual(mode, "kubeconfig")

    def test_forced_modes(self):
        self.assertEqual(agentconf.kube_auth({"KUBE_AUTH": "incluster", "KUBECONFIG": "/k"}, HERE),
                         ("incluster", None))
        mode, _ = agentconf.kube_auth({"KUBE_AUTH": "kubeconfig",
                                       "KUBERNETES_SERVICE_HOST": "x"}, HERE, token_path=self.token)
        self.assertEqual(mode, "kubeconfig")
        with self.assertRaises(ValueError):
            agentconf.kube_auth({"KUBE_AUTH": "token"}, HERE)


class Xmpp(unittest.TestCase):
    def test_defaults(self):
        x = agentconf.xmpp({})
        self.assertEqual((x["jid"], x["server"], x["port"], x["allow_plain"]),
                         ("cluster_agent@localhost", "localhost", 5222, True))

    def test_server_differs_from_domain(self):
        x = agentconf.xmpp({"AGENT_USER": "agent_d1", "XMPP_DOMAIN": "macon.local",
                            "XMPP_SERVER": "host.k3d.internal", "XMPP_PORT": "15222",
                            "XMPP_ALLOW_PLAIN": "0"})
        self.assertEqual(x["jid"], "agent_d1@macon.local")
        self.assertEqual((x["server"], x["port"], x["allow_plain"]),
                         ("host.k3d.internal", 15222, False))

    def test_bad_port(self):
        with self.assertRaises(ValueError):
            agentconf.xmpp({"XMPP_PORT": "0"})
        with self.assertRaises(ValueError):
            agentconf.xmpp({"XMPP_PORT": "five"})


class Backends(unittest.TestCase):
    def test_metric_source(self):
        self.assertEqual(agentconf.metric_source({}),
                         {"kind": "prometheus", "url": "http://localhost:9090", "timeout_s": 5.0})
        s = agentconf.metric_source({"PROMETHEUS_URL": "http://host.k3d.internal:9090/",
                                     "METRIC_TIMEOUT_S": "2"})
        self.assertEqual((s["url"], s["timeout_s"]), ("http://host.k3d.internal:9090", 2.0))

    def test_actuator_uses_the_node_name_label(self):
        self.assertEqual(agentconf.actuator({}),
                         {"kind": "nodeselector", "node_label": "continuum/name"})
        a = agentconf.actuator({"NODE_NAME_LABEL": "kubernetes.io/hostname"})
        self.assertEqual(a["node_label"], "kubernetes.io/hostname")

    def test_load_plugin(self):
        builtins = {"prometheus": dict}
        self.assertIs(agentconf.load_plugin("prometheus", builtins), dict)
        self.assertIs(agentconf.load_plugin("collections:OrderedDict", builtins),
                      __import__("collections").OrderedDict)
        with self.assertRaises(ValueError):
            agentconf.load_plugin("influx", builtins)


class Misc(unittest.TestCase):
    def test_events_dir(self):
        self.assertEqual(os.path.normpath(agentconf.events_dir({}, CHECKOUT)),
                         os.path.join(os.path.dirname(CHECKOUT), "results"))
        self.assertEqual(agentconf.events_dir({}, HERE), os.path.join(os.getcwd(), "results"))
        self.assertEqual(agentconf.events_dir({"RESULTS_DIR": "/results"}, HERE), "/results")
        self.assertIsNone(agentconf.events_dir({"RESULTS_DIR": ""}, HERE))

    def test_config_dir(self):
        self.assertEqual(agentconf.config_dir({}, CHECKOUT), CHECKOUT)
        self.assertEqual(agentconf.config_dir({}, HERE), os.getcwd())
        self.assertEqual(agentconf.config_dir({"AGENT_CONFIG_DIR": "/config"}, HERE), "/config")

    def test_split_list(self):
        self.assertEqual(agentconf.split_list(" a@x, ,b@x,"), ["a@x", "b@x"])
        self.assertEqual(agentconf.split_list(None), [])


if __name__ == "__main__":
    unittest.main()
