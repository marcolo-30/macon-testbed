"""Infra backends without a cluster: k3d plan decisions, config, netem, in-cluster objects,
make counts (python3 -m unittest discover -s macon/tests -t .)."""
import copy
import re
import unittest
from pathlib import Path
from unittest import mock

from macon import cli, infra, scenario, topology
from macon.infra import defaults, incluster, k3d
from macon.scenario import ScenarioError, resolve

REPO = Path(__file__).resolve().parents[2]
SMALL = {"name": "t", "topology": {"fogs": {"fog-1": {"edges": 1}}, "clouds": 1}}


def small(**infra_block):
    raw = copy.deepcopy(SMALL)
    if infra_block:
        raw["infra"] = infra_block
    return resolve(raw, "x.yaml")


def ips(want):
    return {w["container"]: f"172.19.0.{10 + i}" for i, w in enumerate(want["workers"])}


def tc_of(specs, ip_of):
    """The parsed tc state that netem_commands(specs) produces (what the kernel would show)."""
    return {"bands": len(specs) + 1, "priomap": [len(specs)] * 16,
            "netem": {i: {"delay_ms": float(s["delay_ms"]), "jitter_ms": float(s["jitter_ms"]),
                          "loss_pct": float(s["loss_pct"]), "rate_mbit": float(s["rate_mbit"]),
                          "limit": k3d.NETEM_LIMIT if s["rate_mbit"] else 1000}
                      for i, s in enumerate(specs, 1)},
            "filters": {ip_of[s["peer"]]: i for i, s in enumerate(specs, 1)}}


def live_of(want, server_id="srv"):
    """A live cluster that matches `want` exactly."""
    ip_of = ips(want)
    cs = {k3d.server_container(want["cluster"]): {"role": "server", "running": True, "id": server_id, "cpus": 0,
                                                    "memory_mb": 0, "memory_swap_mb": 0,
                                                    "networks": {want["network"]: "172.19.0.2"}}}
    for w in want["workers"]:
        cs[w["container"]] = {"role": "agent", "running": True, "id": w["container"], "cpus": float(w["cpus"]),
                              "memory_mb": float(w["memory_mb"]), "memory_swap_mb": float(w["memory_mb"]),
                              "networks": {want["network"]: ip_of[w["container"]]}}
    return {"exists": True, "containers": cs, "agents": [w["container"] for w in want["workers"]],
            "server_id": server_id, "network_ok": True, "stopped": [], "running": True, "ips": ip_of,
            "kubeconfig_ok": True, "labels": {w["container"]: k3d.node_labels(w) for w in want["workers"]},
            "tainted": True, "system_pods": {d: True for d in k3d.SYSTEM_DEPLOYMENTS},
            "incluster_differs": False,
            "tc": {c: tc_of(specs, ip_of) for c, specs in want["netem"].items()}}


def state_of(want, server_id="srv"):
    return {"cluster_id": server_id, "netprobe_sha": want["netprobe_sha"]}


class Decisions(unittest.TestCase):
    def setUp(self):
        self.sc = scenario.load(REPO / "scenarios" / "current-7.yaml")
        self.want = k3d.desired(self.sc)
        self.live = live_of(self.want)
        self.state = state_of(self.want)

    def kinds(self, want=None, state="same", live=None):
        acts = k3d.decide(want or self.want, self.state if state == "same" else state, live or self.live)
        return [(a["kind"], a["node"]) for a in acts]

    def test_no_change(self):
        self.assertEqual(self.kinds(), [])

    def test_create_when_absent(self):
        acts = k3d.decide(self.want, None, {"exists": False, "containers": {}, "running": False})
        self.assertEqual([a["kind"] for a in acts], ["create"])
        self.assertIn("1 server + 7 workers on network macon_default", acts[0]["text"])

    def test_limits_change_updates_in_place(self):
        sc = copy.deepcopy(self.sc)
        sc["topology"]["tier_profiles"]["edge"]["cpus"] = 2
        for n in sc["nodes"]:
            if n["tier"] == "edge":
                n["cpus"] = 2
        kinds = self.kinds(want=k3d.desired(sc))
        self.assertEqual(kinds, [("limits", f"k3d-continuum-agent-{i}") for i in range(4)])

    def test_memory_swap_counts(self):
        self.live["containers"]["k3d-continuum-agent-6"]["memory_swap_mb"] = -1 / k3d.MIB
        self.assertEqual(self.kinds(), [("limits", "k3d-continuum-agent-6")])

    def test_link_profile_change_reapplies_netem_only(self):
        sc = copy.deepcopy(self.sc)
        sc["topology"]["link_profiles"]["cloud-edge"]["rtt_ms"] = 80
        kinds = self.kinds(want=k3d.desired(sc))
        # every edge and the cloud carry a cloud-edge link; the fogs do not
        self.assertEqual(kinds, [("netem", f"k3d-continuum-agent-{i}") for i in (0, 1, 2, 3, 6)])

    def test_lost_tc_rules_after_restart(self):
        self.live["tc"]["k3d-continuum-agent-2"] = k3d.parse_tc("qdisc noqueue 0: root refcnt 2\n", "")
        acts = k3d.decide(self.want, self.state, self.live)
        self.assertEqual([(a["kind"], a["node"]) for a in acts], [("netem", "k3d-continuum-agent-2")])
        self.assertIn("no netem rules", acts[0]["text"])

    def test_peer_ip_changed(self):
        self.live["ips"]["k3d-continuum-agent-6"] = "172.19.0.99"
        self.assertEqual(self.kinds(), [("netem", f"k3d-continuum-agent-{i}") for i in range(6)])

    def test_labels(self):
        self.live["labels"]["k3d-continuum-agent-1"]["continuum/profile"] = "rpi5"
        del self.live["labels"]["k3d-continuum-agent-2"]["continuum/parent"]
        acts = k3d.decide(self.want, self.state, self.live)
        self.assertEqual([(a["kind"], a["node"]) for a in acts],
                         [("labels", "k3d-continuum-agent-1"), ("labels", "k3d-continuum-agent-2")])
        self.assertIn("profile rpi5 -> rpi", acts[0]["text"])

    def test_recreate_on_count_change(self):
        sc = scenario.from_counts(2, 2, 2, 20000)
        acts = k3d.decide(k3d.desired(sc), self.state, self.live)
        self.assertEqual([a["kind"] for a in acts], ["recreate"])
        self.assertIn("7 workers live, 8 in the scenario", acts[0]["text"])

    def test_recreate_on_name_change(self):
        sc = scenario.from_counts(1, 5, 1, 20000)        # 7 workers too, but agent-4 is edge-5, not fog-1
        acts = k3d.decide(k3d.desired(sc), self.state, self.live)
        self.assertEqual([a["kind"] for a in acts], ["recreate"])
        self.assertIn("k3d-continuum-agent-4 fog-1 -> edge-5", acts[0]["text"])

    def test_recreate_on_network(self):
        self.live["network_ok"] = False
        self.assertEqual(self.kinds(), [("recreate", None)])

    def test_stopped_cluster_starts_first(self):
        self.live.update(running=False, stopped=["k3d-continuum-agent-3"])
        self.assertEqual(self.kinds(), [("start", None)])

    def test_control_plane(self):
        self.live["tainted"] = False
        self.live["system_pods"]["coredns"] = False
        self.assertEqual(self.kinds(), [("taint", None), ("system-pods", None)])

    def test_netprobe_and_incluster(self):
        # adopted cluster (no state, e.g. created by Terraform): rebuild netprobe once
        self.assertEqual(self.kinds(state=None), [("netprobe", None)])
        # state of another cluster instance (recreated outside macon)
        self.assertEqual(self.kinds(state=state_of(self.want, server_id="old")), [("netprobe", None)])
        self.assertEqual(self.kinds(state=dict(self.state, netprobe_sha="x")), [("netprobe", None)])
        self.live["incluster_differs"] = True
        self.assertEqual(self.kinds(), [("incluster", None)])

    def test_netem_refuses_other_changes(self):
        self.live["containers"]["k3d-continuum-agent-0"]["cpus"] = 3.0
        with mock.patch.object(k3d, "observe", lambda sc, want: self.live), \
                mock.patch.object(k3d, "read_state", lambda c: self.state):
            with self.assertRaisesRegex(RuntimeError, "more than netem"):
                k3d.netem(self.sc, dry_run=True, log=lambda *a: None)

    def test_netem_dry_run_lists_nodes(self):
        self.live["tc"]["k3d-continuum-agent-5"] = None
        with mock.patch.object(k3d, "observe", lambda sc, want: self.live), \
                mock.patch.object(k3d, "read_state", lambda c: self.state):
            self.assertEqual(k3d.netem(self.sc, dry_run=True, log=lambda *a: None), ["k3d-continuum-agent-5"])

    def test_plan_has_no_side_effects(self):
        with mock.patch.object(k3d, "observe", lambda sc, want: self.live), \
                mock.patch.object(k3d, "read_state", lambda c: self.state), \
                mock.patch.object(k3d, "network_exists", lambda n: True), \
                mock.patch.object(k3d, "_run", side_effect=AssertionError("no commands in plan")):
            self.assertEqual(k3d.plan(self.sc), [])

    def test_preconditions(self):
        want = dict(self.want, ram_budget_mb=1000)
        with self.assertRaisesRegex(RuntimeError, "above ram_budget_mb"):
            k3d.check_preconditions(want)
        with self.assertRaisesRegex(RuntimeError, "between 2 and 16"):
            k3d.check_preconditions(dict(self.want, workers=self.want["workers"][:1]))


class Rendering(unittest.TestCase):
    def test_k3d_config(self):
        self.assertEqual(k3d.k3d_config("continuum", "macon_default", 7), """apiVersion: k3d.io/v1alpha5
kind: Simple
metadata:
  name: continuum
servers: 1
agents: 7
network: macon_default
options:
  k3s:
    extraArgs:
      - arg: --disable=traefik
        nodeFilters: ["server:*"]
      - arg: "--kubelet-arg=eviction-hard=imagefs.available<2%,nodefs.available<2%"
        nodeFilters: ["server:*", "agent:*"]
      - arg: "--kubelet-arg=image-gc-high-threshold=98"
        nodeFilters: ["server:*", "agent:*"]
      - arg: "--kubelet-arg=image-gc-low-threshold=95"
        nodeFilters: ["server:*", "agent:*"]
""")
        import yaml
        cfg = yaml.safe_load(k3d.k3d_config("continuum", "macon_default", 7))
        self.assertEqual(len(cfg["options"]["k3s"]["extraArgs"]), 4)

    def test_desired_workers_order_and_labels(self):
        sc = scenario.load(REPO / "scenarios" / "current-7.yaml")
        want = k3d.desired(sc)
        self.assertEqual([(w["container"], w["name"]) for w in want["workers"]],
                         [(f"k3d-continuum-agent-{i}", n) for i, n in
                          enumerate(["edge-1", "edge-2", "edge-3", "edge-4", "fog-1", "fog-2", "cloud-1"])])
        self.assertEqual(k3d.node_labels(want["workers"][2]),
                         {"continuum/name": "edge-3", "continuum/tier": "edge", "continuum/profile": "rpi",
                          "continuum/type": "sim", "continuum/parent": "fog-2"})
        self.assertNotIn("continuum/parent", k3d.node_labels(want["workers"][4]))
        self.assertEqual((want["workers"][6]["cpus"], want["workers"][6]["memory_mb"]), (4, 4096))

    def test_cluster_name_parameter(self):
        sc = small(cluster_name="macontest")
        want = k3d.desired(sc)
        self.assertEqual(want["workers"][0]["container"], "k3d-macontest-agent-0")
        self.assertIn("name: macontest\n", want["config"])
        self.assertEqual(sc["infra"]["kubeconfig"],
                         str(REPO / "infra" / ".generated" / "kubeconfig-macontest.yaml"))
        self.assertEqual(k3d.paths("macontest")["state"].name, "state-macontest.json")


class Netem(unittest.TestCase):
    def setUp(self):
        self.sc = scenario.load(REPO / "scenarios" / "current-7.yaml")
        self.specs = k3d.netem_specs(self.sc, "continuum")

    def test_specs_as_terraform(self):
        # infra/main.tf: "<peer>:<rtt/2>:<jitter>:<loss>:<rate>" for every link of the node, link order
        self.assertEqual([k3d.spec_string(s) for s in self.specs["k3d-continuum-agent-0"]], [
            "k3d-continuum-agent-1:10:2:0.5:100",      # edge-2, same fog (20 ms)
            "k3d-continuum-agent-2:20:4:0.7:50",       # edge-3, other fog (40 ms)
            "k3d-continuum-agent-3:20:4:0.7:50",
            "k3d-continuum-agent-4:5:1:0.5:100",       # fog-1 (10 ms)
            "k3d-continuum-agent-5:15:3:0.6:50",       # fog-2 (30 ms)
            "k3d-continuum-agent-6:25:5:0.5:20",       # cloud-1 (50 ms)
        ])
        self.assertEqual([k3d.spec_string(s) for s in self.specs["k3d-continuum-agent-6"]][-2:],
                         ["k3d-continuum-agent-4:20:2:0.05:50", "k3d-continuum-agent-5:20:2:0.05:50"])
        self.assertEqual(sum(len(v) for v in self.specs.values()), 42)        # 21 links, both ends

    def test_commands_as_netem_apply_sh(self):
        specs = [{"peer": "p1", "delay_ms": 5, "jitter_ms": 1, "loss_pct": 0.5, "rate_mbit": 100},
                 {"peer": "p2", "delay_ms": 1, "jitter_ms": 0.2, "loss_pct": 0, "rate_mbit": 0}]
        cmds = [" ".join(c) for c in k3d.netem_commands(specs, {"p1": "10.0.0.1", "p2": "10.0.0.2"})]
        self.assertEqual(cmds, [
            "qdisc add dev eth0 root handle 1: prio bands 3 priomap " + " ".join(["2"] * 16),
            "qdisc add dev eth0 parent 1:1 handle 10: netem delay 5ms 1ms loss 0.5% rate 100mbit limit 10000",
            "filter add dev eth0 protocol ip parent 1: prio 1 u32 match ip dst 10.0.0.1/32 flowid 1:1",
            "qdisc add dev eth0 parent 1:2 handle 20: netem delay 1ms 0.2ms loss 0%",
            "filter add dev eth0 protocol ip parent 1: prio 1 u32 match ip dst 10.0.0.2/32 flowid 1:2",
        ])
        script = k3d.netem_script(specs, {"p1": "10.0.0.1", "p2": "10.0.0.2"})
        self.assertTrue(script.startswith("tc qdisc del dev eth0 root 2>/dev/null || true\nset -e\ntc qdisc add"))

    def test_netem_apply_sh_still_matches(self):
        # the shell script stays the reference until infra/ is deleted
        sh = (REPO / "scripts" / "netem-apply.sh").read_text()
        self.assertIn('prio bands "${bands}" priomap ${prio_map}', sh)
        self.assertIn('netem delay "${delay}ms" "${jitter}ms" loss "${loss}%" "${rate_args[@]}"', sh)
        self.assertIn('rate_args=(rate "${rate}mbit" limit 10000)', sh)
        self.assertIn('match ip dst "${ip}/32" flowid "1:${i}"', sh)
        self.assertIn(defaults.NETEM_IMAGE, sh)

    # Captured from a k3d node (netshoot tc, iproute2 6.x) after applying two links
    QDISC = """qdisc prio 1: root refcnt 17 bands 3 priomap 2 2 2 2 2 2 2 2 2 2 2 2 2 2 2 2
qdisc netem 10: parent 1:1 limit 10000 delay 5ms  1ms loss 0.5% rate 100Mbit seed 1944686185592893663
qdisc netem 20: parent 1:2 limit 10000 delay 25ms  5ms loss 0.5% rate 20Mbit seed 15279694004532556031
"""
    FILTER = """filter parent 1: protocol ip pref 1 u32 chain 0
filter parent 1: protocol ip pref 1 u32 chain 0 fh 800: ht divisor 1
filter parent 1: protocol ip pref 1 u32 chain 0 fh 800::800 order 2048 key ht 800 bkt 0 flowid 1:1 not_in_hw
  match ac130013/ffffffff at 16
filter parent 1: protocol ip pref 1 u32 chain 0 fh 800::801 order 2049 key ht 800 bkt 0 flowid 1:2 not_in_hw
  match ac130014/ffffffff at 16
"""
    LIVE_SPECS = [{"peer": "fog", "delay_ms": 5, "jitter_ms": 1, "loss_pct": 0.5, "rate_mbit": 100},
                  {"peer": "cloud", "delay_ms": 25, "jitter_ms": 5, "loss_pct": 0.5, "rate_mbit": 20}]
    LIVE_IPS = {"fog": "172.19.0.19", "cloud": "172.19.0.20"}

    def test_parse_tc(self):
        live = k3d.parse_tc(self.QDISC, self.FILTER)
        self.assertEqual(live["bands"], 3)
        self.assertEqual(live["filters"], {"172.19.0.19": 1, "172.19.0.20": 2})
        self.assertEqual(live["netem"][2], {"delay_ms": 25.0, "jitter_ms": 5.0, "loss_pct": 0.5,
                                            "rate_mbit": 20.0, "limit": 10000})
        self.assertEqual(k3d.netem_diff(self.LIVE_SPECS, self.LIVE_IPS, live), [])

    def test_netem_diff(self):
        live = k3d.parse_tc(self.QDISC, self.FILTER)
        specs = copy.deepcopy(self.LIVE_SPECS)
        specs[1]["delay_ms"] = 40
        self.assertEqual(k3d.netem_diff(specs, self.LIVE_IPS, live), ["cloud: delay_ms live 25 -> 40"])
        self.assertEqual(k3d.netem_diff(self.LIVE_SPECS, dict(self.LIVE_IPS, cloud="172.19.0.30"), live),
                         ["no filter for cloud (172.19.0.30)"])
        self.assertIn("1 wanted", k3d.netem_diff(specs[:1], self.LIVE_IPS, live)[0])
        self.assertEqual(k3d.netem_diff(specs, self.LIVE_IPS, None), ["tc rules could not be read"])

    def test_tc_units(self):
        q = k3d.parse_tc("qdisc prio 1: root refcnt 2 bands 2 priomap 1 1\n"
                         "qdisc netem 10: parent 1:1 limit 1000 delay 1ms  200us rate 1Gbit\n", "")
        self.assertEqual(q["netem"][1], {"delay_ms": 1.0, "jitter_ms": 0.2, "loss_pct": 0.0, "rate_mbit": 1000.0,
                                         "limit": 1000})


class InCluster(unittest.TestCase):
    def test_render(self):
        sc = scenario.load(REPO / "scenarios" / "hetero.yaml")
        docs = incluster.render(sc, "collector.example:4317")
        kinds = [(d["kind"], d["metadata"]["name"]) for d in docs]
        self.assertEqual(kinds[:5], [("Namespace", "observability"), ("ServiceAccount", "otel-agent"),
                                     ("ClusterRole", "otel-agent"), ("ClusterRoleBinding", "otel-agent"),
                                     ("ConfigMap", "otel-agent-config")])
        ds = [d for d in docs if d["kind"] == "DaemonSet" and d["metadata"]["name"] != "netprobe"]
        self.assertEqual([d["metadata"]["name"] for d in ds], [f"otel-agent-{n['name']}" for n in sc["nodes"]])
        self.assertEqual(kinds[-1], ("DaemonSet", "netprobe"))
        conf = docs[4]["data"]["config.yaml"]
        self.assertIn("endpoint: collector.example:4317", conf)
        self.assertNotIn("host.k3d.internal", conf)
        self.assertIn("${env:K8S_NODE_IP}", conf)              # collector env refs left alone
        for d, n in zip(ds, sc["nodes"]):
            spec = d["spec"]["template"]["spec"]
            self.assertEqual(spec["nodeSelector"], {"continuum/name": n["name"]})
            self.assertEqual(d["spec"]["selector"]["matchLabels"], {"app": "otel-agent", "node": n["name"]})
            env = {e["name"]: e.get("value") for e in spec["containers"][0]["env"]}
            self.assertEqual((env["CONTINUUM_NODE"], env["K8S_NODE_TIER"], env["CONTINUUM_PROFILE"],
                              env["CONTINUUM_TYPE"]), (n["name"], n["tier"], n["profile"], "sim"))
        self.assertIn("rpi5", [d["spec"]["template"]["spec"]["containers"][0]["env"][4]["value"] for d in ds])

    def test_no_placeholder_left(self):
        sc = scenario.load(REPO / "scenarios" / "current-7.yaml")
        text = str(incluster.render(sc, defaults.K3D_COLLECTOR))
        self.assertIsNone(re.search(r"\$\{(name|tier|profile)\}", text))

    def test_stale_daemonsets(self):
        sc = small()
        kube = mock.Mock()
        kube.run.return_value = mock.Mock(returncode=0, stdout="daemonset.apps/netprobe\ndaemonset.apps/otel-agent\n"
                                          "daemonset.apps/otel-agent-edge-1\ndaemonset.apps/otel-agent-edge-9\n")
        self.assertEqual(incluster.stale_daemonsets(sc, kube), ["otel-agent", "otel-agent-edge-9"])

    def test_missing_namespace_differs_without_kubectl_diff(self):
        # an interrupted `up`: the cluster exists, the observability namespace does not yet
        sc = small()
        calls = []

        def run(args, **kw):
            calls.append(args)
            missing = args[:2] == ["get", "namespace"] and args[2] == incluster.NAMESPACE
            return mock.Mock(returncode=1 if missing else 0, stdout="", stderr="")
        kube = mock.Mock(run=run)
        self.assertTrue(incluster.differs(sc, kube, defaults.K3D_COLLECTOR))
        self.assertNotIn("diff", [a[0] for a in calls])

    def test_existing_namespaces_use_kubectl_diff(self):
        sc = small()
        calls = []

        def run(args, **kw):
            calls.append(args)
            return mock.Mock(returncode=0, stdout="", stderr="")
        self.assertFalse(incluster.differs(sc, mock.Mock(run=run), defaults.K3D_COLLECTOR))
        self.assertIn(["diff", "-f", "-"], calls)


class Counts(unittest.TestCase):
    def test_from_counts_equals_current_7(self):
        sc = scenario.from_counts(2, 2, 1, 13000)
        cur = scenario.load(REPO / "scenarios" / "current-7.yaml")
        self.assertEqual(sc["nodes"], cur["nodes"])
        self.assertEqual(sc["topology"], cur["topology"])
        self.assertEqual(k3d.desired(sc)["netem"], k3d.desired(cur)["netem"])
        self.assertEqual(sc["infra"]["backend"], "k3d")

    def test_from_counts_rules(self):
        with self.assertRaisesRegex(ScenarioError, "EDGE_PER_FOG: expected an integer >= 1"):
            scenario.from_counts(1, 0, 1)
        with self.assertRaisesRegex(ScenarioError, "above ram_budget_mb \\(9000 MB\\)"):
            scenario.from_counts(2, 2, 1)                  # 12288 MB of ceilings, make's default budget 9000
        with self.assertRaisesRegex(ScenarioError, "between 2 and 16"):
            scenario.from_counts(4, 3, 1, 99999)

    def test_cli_counts(self):
        args = cli.parser().parse_args(["infra", "plan", "--fog", "2", "--edge-per-fog", "2", "--cloud", "1",
                                        "--ram-budget-mb", "13000", "--cluster-name", "macontest"])
        sc = cli.infra_scenario(args)
        self.assertEqual(len(sc["nodes"]), 7)
        self.assertEqual(sc["infra"]["cluster_name"], "macontest")
        self.assertTrue(sc["infra"]["kubeconfig"].endswith("kubeconfig-macontest.yaml"))
        with self.assertRaisesRegex(ScenarioError, "all of --fog"):
            cli.infra_scenario(cli.parser().parse_args(["infra", "plan", "--fog", "2"]))

    def test_makefile_uses_python(self):
        mk = (REPO / "Makefile").read_text()
        for target in ("cluster-up", "cluster-down", "cluster-plan", "topology", "netem-reapply"):
            recipe = re.search(rf"^{target}:.*\n((?:\t.*\n)+)", mk, re.M).group(1)
            self.assertIn("$(INFRA)", recipe, target)
            self.assertNotIn("terraform", recipe, target)
        self.assertIn("INFRA_COUNTS = --fog $(FOG) --edge-per-fog $(EDGE_PER_FOG) --cloud $(CLOUD) "
                      "--ram-budget-mb $(RAM_BUDGET_MB)", mk)


class InfraBlock(unittest.TestCase):
    def test_default(self):
        self.assertEqual(small()["infra"], {
            "backend": "k3d", "cluster_name": "continuum", "docker_network": "macon_default",
            "kubeconfig": str(REPO / "infra" / ".generated" / "kubeconfig-continuum.yaml"),
            "collector": "host.k3d.internal:4317", "prometheus_url": "http://localhost:9090"})

    def test_existing(self):
        inf = small(backend="existing", kubeconfig="clusters/lab.yaml", collector="10.0.0.5:4317")["infra"]
        self.assertEqual(inf, {"backend": "existing", "kubeconfig": str(REPO / "clusters" / "lab.yaml"),
                               "collector": "10.0.0.5:4317", "prometheus_url": "http://localhost:9090",
                               "label_nodes": False})

    def test_errors(self):
        for block, msg in [
            ({"backend": "nomad"}, "infra.backend: must be 'k3d' or 'existing'"),
            ({"backend": "existing", "collector": "a:1"}, "infra: missing required key 'kubeconfig'"),
            ({"backend": "k3d", "kubeconfig": "x"}, "infra: unknown key\\(s\\) kubeconfig"),
            ({"backend": "k3d", "collector": "nohost"}, "infra.collector: expected <host>:<port>"),
            ({"backend": "existing", "kubeconfig": "k", "collector": "a:1", "label_nodes": "yes"},
             "infra.label_nodes: expected true or false"),
            ({"cluster_name": "Bad_Name"}, "infra.cluster_name"),
            ({"prometheus_url": "localhost:9090"}, "infra.prometheus_url: expected an http"),
        ]:
            with self.subTest(block=block), self.assertRaisesRegex(ScenarioError, msg):
                small(**block)

    def test_backend_lookup(self):
        self.assertIs(infra.backend("k3d"), k3d)
        self.assertIs(infra.of(small()), k3d)
        with self.assertRaisesRegex(ValueError, "unknown infra backend"):
            infra.backend("nomad")


if __name__ == "__main__":
    unittest.main()
