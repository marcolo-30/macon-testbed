"""Scenario file: parse, validate and resolve (docs/scenario.md, section 1).

`load(path)` returns plain dicts (the shape documented in docs/scenario.md,
"Resolved scenario"); every other module codes against that shape.
"""
import os
import re
from pathlib import Path

import yaml

from macon import images as images_mod, paths, topology
from macon.infra import defaults as infra_defaults

NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
FOG_RE = re.compile(r"^fog-([1-9][0-9]*)$")

APP_TYPES = ("ubench", "qos-app", "container")
ARMS = ("none", "cloud", "reactive")  # plus any policy in agent/policies/ (proactive, passive, ...)
QOS_TERMS = ("latency", "throughput", "errors")
DEFAULT_RAM_BUDGET_MB = 13000
DEFAULT_LOAD = {"profile": "ramp", "seed": 1, "scale": 1.0}
HOSTPORT_RE = re.compile(r"^[A-Za-z0-9.-]+:[0-9]{1,5}$")


class ScenarioError(Exception):
    """Invalid scenario: the message says what to fix."""


def _fail(msg):
    raise ScenarioError(msg)


def _keys(obj, where, allowed, required=()):
    if not isinstance(obj, dict):
        _fail(f"{where}: expected a mapping, got {type(obj).__name__}")
    unknown = sorted(set(obj) - set(allowed))
    if unknown:
        _fail(f"{where}: unknown key(s) {', '.join(map(str, unknown))} (allowed: {', '.join(allowed)})")
    for k in required:
        if k not in obj:
            _fail(f"{where}: missing required key '{k}'")


def _name(value, where, max_len=63):
    if not isinstance(value, str) or not NAME_RE.match(value) or len(value) > max_len:
        _fail(f"{where}: '{value}' must match [a-z0-9-]+ (no leading/trailing '-', at most {max_len} chars)")
    return value


def _int(value, where, minimum):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        _fail(f"{where}: expected an integer >= {minimum}, got {value!r}")
    return value


def _number(value, where, positive=True):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (positive and value <= 0):
        _fail(f"{where}: expected a {'positive ' if positive else ''}number, got {value!r}")
    return value


def _node_values(spec, where, allowed=topology.NODE_FIELDS):
    """Validated subset of {profile, cpus, memory_mb} found in spec."""
    out = {}
    if "profile" in spec and "profile" in allowed:
        out["profile"] = _name(spec["profile"], f"{where}.profile")
    if "cpus" in spec:
        out["cpus"] = _number(spec["cpus"], f"{where}.cpus")
    if "memory_mb" in spec:
        out["memory_mb"] = _int(spec["memory_mb"], f"{where}.memory_mb", 64)
    return out


def _tier_profiles(raw):
    """Design defaults with the scenario's partial per-tier values merged over them."""
    tiers = {t: dict(v) for t, v in topology.tier_profiles().items()}
    if raw is None:
        return tiers
    _keys(raw, "topology.tier_profiles", topology.TIERS)
    for tier, spec in raw.items():
        where = f"topology.tier_profiles.{tier}"
        _keys(spec, where, topology.NODE_FIELDS)
        tiers[tier].update(_node_values(spec, where))
    return tiers


def _link_profiles(raw):
    """Design defaults with the scenario's partial per-relation values merged over them."""
    links = {k: dict(v) for k, v in topology.link_profiles().items()}
    if raw is None:
        return links
    _keys(raw, "topology.link_profiles", topology.LINK_KEYS)
    for rel, spec in raw.items():
        where = f"topology.link_profiles.{rel}"
        _keys(spec, where, ("rtt_ms", "jitter_ms", "loss_pct", "rate_mbit"))
        for k, v in spec.items():
            _number(v, f"{where}.{k}", positive=False)
            if v < 0 or (k == "loss_pct" and v > 100):
                _fail(f"{where}.{k}: expected a number {'between 0 and 100' if k == 'loss_pct' else '>= 0'}, got {v!r}")
            links[rel][k] = v
    return links


def _topology(raw):
    _keys(raw, "topology", ("fogs", "clouds", "ram_budget_mb", "tier_profiles", "link_profiles", "nodes"),
          required=("fogs",))
    fogs = raw["fogs"]
    if not isinstance(fogs, dict) or not fogs:
        _fail("topology.fogs: expected a non-empty mapping such as {fog-1: {edges: 2}}")
    indexed = []
    for key, spec in fogs.items():
        m = FOG_RE.match(str(key))
        if not m:
            _fail(f"topology.fogs: fog names must be fog-1, fog-2, ... (got '{key}')")
        spec = {} if spec is None else spec
        _keys(spec, f"topology.fogs.{key}", ("edges",) + topology.NODE_FIELDS, required=("edges",))
        indexed.append((int(m.group(1)), key, _int(spec["edges"], f"topology.fogs.{key}.edges", 0),
                        _node_values(spec, f"topology.fogs.{key}")))
    indexed.sort()
    expected = [f"fog-{i}" for i in range(1, len(indexed) + 1)]
    if [k for _, k, _, _ in indexed] != expected:
        _fail(f"topology.fogs: fogs must be numbered from 1 without gaps ({', '.join(expected)}), "
              f"got {', '.join(k for _, k, _, _ in indexed)}")
    clouds = _int(raw.get("clouds", 0), "topology.clouds", 0)
    budget = _int(raw.get("ram_budget_mb", DEFAULT_RAM_BUDGET_MB), "topology.ram_budget_mb", 1)
    design = {"tier_profiles": _tier_profiles(raw.get("tier_profiles")),
              "link_profiles": _link_profiles(raw.get("link_profiles"))}
    node_over = {k: v for _, k, _, v in indexed if v}
    nodes_raw = raw.get("nodes")
    if nodes_raw is not None:
        if not isinstance(nodes_raw, dict):
            _fail("topology.nodes: expected a mapping such as {edge-2: {cpus: 2, memory_mb: 2048, profile: rpi5}}")
        for nname, spec in nodes_raw.items():
            where = f"topology.nodes.{nname}"
            _keys(spec, where, topology.NODE_FIELDS)
            vals = _node_values(spec, where)
            both = sorted(set(vals) & set(node_over.get(nname, {})))
            if both:
                _fail(f"{where}: {', '.join(both)} also set in topology.fogs.{nname}; set it in one place")
            node_over.setdefault(nname, {}).update(vals)
    return [(k, e) for _, k, e, _ in indexed], clouds, budget, design, node_over


def _apply_node_values(nodes, design, node_over):
    """Every node gets its effective profile, cpus and memory_mb (own values over its tier's)."""
    names = [n["name"] for n in nodes]
    for nname in node_over:
        if nname not in names:
            _fail(f"topology.nodes: unknown node '{nname}' (nodes: {', '.join(names)})")
    cores = {}
    for n in nodes:
        tp = design["tier_profiles"][n["tier"]]
        n.update({k: node_over.get(n["name"], {}).get(k, tp[k]) for k in topology.NODE_FIELDS})
        seen = cores.setdefault(n["profile"], (n["cpus"], n["name"]))
        if seen[0] != n["cpus"]:
            _fail(f"topology: profile '{n['profile']}' has {seen[0]} cpus on {seen[1]} but {n['cpus']} on "
                  f"{n['name']}; a profile name means one CPU quota (the agents size nodes by profile): "
                  f"give {n['name']} its own profile")


def _nodes(fogs, clouds):
    """Edges numbered across fogs in order (fog-1's first), then fogs, then clouds."""
    edges, n = [], 0
    for fog, count in fogs:
        for _ in range(count):
            n += 1
            edges.append({"name": f"edge-{n}", "tier": "edge", "parent": fog, "domain": None})
    fog_nodes = [{"name": f, "tier": "fog", "parent": None, "domain": None} for f, _ in fogs]
    cloud_nodes = [{"name": f"cloud-{i}", "tier": "cloud", "parent": None, "domain": None}
                   for i in range(1, clouds + 1)]
    return edges + fog_nodes + cloud_nodes


def _domains(raw, fog_names, nodes):
    owner = {}
    domains = {}
    if raw is not None:
        if not isinstance(raw, dict) or not raw:
            _fail("domains: expected a non-empty mapping such as {d1: {fogs: [fog-1]}} (or omit it)")
        for dname, spec in raw.items():
            _name(dname, f"domains.{dname}")
            _keys(spec, f"domains.{dname}", ("fogs",), required=("fogs",))
            fl = spec["fogs"]
            if not isinstance(fl, list) or not fl:
                _fail(f"domains.{dname}.fogs: expected a non-empty list of fog names")
            for f in fl:
                if f not in fog_names:
                    _fail(f"domains.{dname}: unknown fog '{f}' (fogs: {', '.join(fog_names)})")
                if f in owner:
                    _fail(f"domains: {f} is in both '{owner[f]}' and '{dname}' (a fog belongs to at most one domain)")
                owner[f] = dname
            domains[dname] = sorted(fl, key=fog_names.index)
    # Fogs not listed get their own domain d<i> (fog-i)
    for f in fog_names:
        if f not in owner:
            dname = "d" + f.split("-")[1]
            if dname in domains:
                _fail(f"domains: {f} is in no domain and its default domain name '{dname}' is taken; "
                      "list it in a domain explicitly")
            domains[dname] = [f]
            owner[f] = dname
    result = {}
    for dname in sorted(domains, key=lambda d: min(fog_names.index(f) for f in domains[d])):
        members = []
        for f in domains[dname]:
            members.append(f)
            members += [n["name"] for n in nodes if n["tier"] == "edge" and n["parent"] == f]
        result[dname] = {"fogs": domains[dname], "nodes": members}
    for n in nodes:
        if n["tier"] == "fog":
            n["domain"] = owner[n["name"]]
        elif n["tier"] == "edge":
            n["domain"] = owner[n["parent"]]
    return result


def _qos(raw, where):
    if raw is None:
        _fail(f"{where}: missing (kind: simple or graded with slo_ms, or kind: composite with terms)")
    _keys(raw, where, ("kind", "slo_ms", "tau_ms", "terms"), required=("kind",))
    kind = raw["kind"]
    if kind == "simple":
        _keys(raw, where, ("kind", "slo_ms"), required=("slo_ms",))
        return {"kind": "simple", "slo_ms": _number(raw["slo_ms"], f"{where}.slo_ms")}
    if kind == "graded":
        _keys(raw, where, ("kind", "slo_ms", "tau_ms"), required=("slo_ms",))
        return {"kind": "graded", "slo_ms": _number(raw["slo_ms"], f"{where}.slo_ms"),
                "tau_ms": _number(raw.get("tau_ms", 1000), f"{where}.tau_ms")}
    if kind == "composite":
        _keys(raw, where, ("kind", "terms"), required=("terms",))
        terms = raw["terms"]
        if not isinstance(terms, list) or not terms:
            _fail(f"{where}.terms: expected a non-empty list")
        out, seen = [], set()
        for i, t in enumerate(terms):
            tw = f"{where}.terms[{i}]"
            _keys(t, tw, ("metric", "slo_ms", "weight"), required=("metric", "weight"))
            if t["metric"] not in QOS_TERMS:
                _fail(f"{tw}.metric: must be one of {', '.join(QOS_TERMS)} (got '{t['metric']}')")
            if t["metric"] in seen:
                _fail(f"{tw}.metric: '{t['metric']}' appears twice")
            seen.add(t["metric"])
            term = {"metric": t["metric"], "weight": _number(t["weight"], f"{tw}.weight")}
            if t["metric"] == "latency":
                if "slo_ms" not in t:
                    _fail(f"{tw}: the latency term needs slo_ms")
                term["slo_ms"] = _number(t["slo_ms"], f"{tw}.slo_ms")
            elif "slo_ms" in t:
                _fail(f"{tw}: slo_ms only applies to the latency term")
            out.append(term)
        total = sum(t["weight"] for t in out)
        for t in out:                     # weights normalised to sum 1
            t["weight"] = t["weight"] / total
        return {"kind": "composite", "terms": out}
    _fail(f"{where}.kind: must be 'simple', 'graded' or 'composite' (got '{kind}')")


def _load(raw, where):
    raw = {} if raw is None else raw
    _keys(raw, where, ("profile", "seed", "scale"))
    load = dict(DEFAULT_LOAD, **raw)
    if not isinstance(load["profile"], str) or not paths.find(f"loadgen/profiles/{load['profile']}.json").is_file():
        _fail(f"{where}.profile: loadgen/profiles/{load['profile']}.json not found")
    _int(load["seed"], f"{where}.seed", 0)
    load["scale"] = float(_number(load["scale"], f"{where}.scale"))
    return load


def _apps(raw, domains):
    if raw is None:
        return []
    if not isinstance(raw, list):
        _fail("apps: expected a list")
    apps, names = [], set()
    for i, a in enumerate(raw):
        where = f"apps[{i}]"
        _keys(a, where, ("name", "type", "domain", "spec", "qos", "load", "params"),
              required=("name", "type", "domain", "qos"))
        name = _name(a["name"], f"{where}.name", max_len=59)   # namespace app-<name> <= 63
        where = f"apps.{name}"
        if name in names:
            _fail(f"{where}: duplicate app name")
        names.add(name)
        if a["type"] not in APP_TYPES:
            _fail(f"{where}.type: must be one of {', '.join(APP_TYPES)} (got '{a['type']}')")
        if a["domain"] not in domains:
            _fail(f"{where}.domain: unknown domain '{a['domain']}' (domains: {', '.join(domains)})")
        params = a.get("params") or {}
        if not isinstance(params, dict):
            _fail(f"{where}.params: expected a mapping")
        apps.append({
            "name": name,
            "type": a["type"],
            "domain": a["domain"],
            "namespace": f"app-{name}",
            "spec": a.get("spec"),
            "qos": _qos(a["qos"], f"{where}.qos"),
            "load": _load(a.get("load"), f"{where}.load"),
            "params": params,
        })
    return apps


def _agents(raw):
    raw = {} if raw is None else raw
    _keys(raw, "agents", ("policy", "params", "cloud_agent", "arm_params", "env", "per_app"))
    policy = raw.get("policy", "passive")
    if policy != "passive" and not (isinstance(policy, str) and paths.find(f"agent/policies/{policy}.py").is_file()):
        _fail(f"agents.policy: 'passive' or a file in agent/policies/ (agent/policies/{policy}.py not found)")
    params = raw.get("params") or {}
    if not isinstance(params, dict):
        _fail("agents.params: expected a mapping")
    cloud_agent = raw.get("cloud_agent", True)
    if not isinstance(cloud_agent, bool):
        _fail("agents.cloud_agent: expected true or false")
    arm_params = raw.get("arm_params") or {}
    if not isinstance(arm_params, dict) or not all(isinstance(v, dict) for v in arm_params.values()):
        _fail("agents.arm_params: expected {arm: {param: value}}")
    out = {"policy": policy, "params": params, "cloud_agent": cloud_agent}
    if arm_params:
        out["arm_params"] = arm_params
    if raw.get("env"):
        out["env"] = raw["env"]
    per_app = raw.get("per_app") or {}
    if not isinstance(per_app, dict):
        _fail("agents.per_app: expected {app: {priority, params}}")
    for app, spec in per_app.items():
        where = f"agents.per_app.{app}"
        _keys(spec, where, ("priority", "params"))
        if spec.get("priority") is not None:
            _int(spec["priority"], f"{where}.priority", 0)
        if not isinstance(spec.get("params") or {}, dict):
            _fail(f"{where}.params: expected a mapping")
    if per_app:
        out["per_app"] = {app: dict(spec) for app, spec in per_app.items()}
    return out


def _hostport(value, where):
    if not isinstance(value, str) or not HOSTPORT_RE.match(value):
        _fail(f"{where}: expected <host>:<port>, got {value!r}")
    return value


def _url(value, where):
    if not isinstance(value, str) or not re.match(r"^https?://[^\s/]+", value):
        _fail(f"{where}: expected an http(s):// URL, got {value!r}")
    return value.rstrip("/")


def _infra(raw, workspace=None):
    """infra block: where the cluster runs. Defaults filled (docs/scenario.md, "Infrastructure").
    Generated and relative kubeconfig paths are in the workspace (macon/paths.py)."""
    repo = Path(workspace) if workspace is not None else paths.workspace()
    raw = {"backend": "k3d"} if raw is None else raw
    if not isinstance(raw, dict):
        _fail("infra: expected a mapping such as {backend: k3d}")
    backend = raw.get("backend", "k3d")
    if backend == "k3d":
        _keys(raw, "infra", ("backend", "cluster_name", "docker_network", "collector", "prometheus_url"))
        name = _name(raw.get("cluster_name", infra_defaults.CLUSTER_NAME), "infra.cluster_name", max_len=32)
        network = raw.get("docker_network", infra_defaults.DOCKER_NETWORK)
        if not isinstance(network, str) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", network):
            _fail(f"infra.docker_network: expected a Docker network name, got {network!r}")
        return {"backend": "k3d", "cluster_name": name, "docker_network": network,
                "kubeconfig": str(repo / "infra" / ".generated" / f"kubeconfig-{name}.yaml"),
                "collector": _hostport(raw.get("collector", infra_defaults.K3D_COLLECTOR), "infra.collector"),
                "prometheus_url": _url(raw.get("prometheus_url", infra_defaults.PROMETHEUS_URL),
                                       "infra.prometheus_url")}
    if backend == "existing":
        _keys(raw, "infra", ("backend", "kubeconfig", "collector", "prometheus_url", "label_nodes",
                             "nodes", "emulate_latency"),
              required=("kubeconfig", "collector"))
        kc = raw["kubeconfig"]
        if not isinstance(kc, str) or not kc:
            _fail("infra.kubeconfig: expected the path of a kubeconfig file")
        kc = os.path.expanduser(kc)
        label = raw.get("label_nodes", False)
        if not isinstance(label, bool):
            _fail("infra.label_nodes: expected true or false")
        return {"backend": "existing",
                "kubeconfig": kc if os.path.isabs(kc) else str(repo / kc),
                "collector": _hostport(raw["collector"], "infra.collector"),
                "prometheus_url": _url(raw.get("prometheus_url", infra_defaults.PROMETHEUS_URL),
                                       "infra.prometheus_url"),
                "label_nodes": label,
                **{k: raw[k] for k in ("nodes", "emulate_latency") if k in raw}}
    _fail(f"infra.backend: must be 'k3d' or 'existing' (got {backend!r})")


def resolve(raw, path, workspace=None):
    """Validate a parsed scenario (dict) and return the resolved plain-dict form.
    `workspace` (default macon.paths.workspace()) holds the generated kubeconfigs."""
    _keys(raw, "scenario", ("name", "topology", "infra", "images", "domains", "apps", "agents", "arms", "seeds"),
          required=("name", "topology"))
    name = _name(raw["name"], "name", max_len=40)
    fogs, clouds, budget, design, node_over = _topology(raw["topology"])
    infra = _infra(raw.get("infra"), workspace)
    try:
        images = images_mod.resolve_block(raw.get("images"), infra["backend"])
    except images_mod.ImagesError as e:
        _fail(str(e))
    nodes = _nodes(fogs, clouds)
    _apply_node_values(nodes, design, node_over)

    workers = len(nodes)
    if not 2 <= workers <= 16:
        _fail(f"topology: {workers} workers; the cluster needs between 2 and 16 "
              "(tc prio supports at most 16 bands, one per peer)")
    ram = sum(n["memory_mb"] for n in nodes)
    if ram > budget:
        _fail(f"topology: worker memory ceilings add up to {ram} MB, above ram_budget_mb ({budget} MB); "
              "remove nodes or raise topology.ram_budget_mb")

    domains = _domains(raw.get("domains"), [f for f, _ in fogs], nodes)
    apps = _apps(raw.get("apps"), domains)
    agents = _agents(raw.get("agents"))
    for app in agents.get("per_app", {}):
        if app not in {a["name"] for a in apps}:
            _fail(f"agents.per_app.{app}: unknown app (apps: {', '.join(a['name'] for a in apps) or 'none'})")

    arms = raw.get("arms", ["reactive"])
    if not isinstance(arms, list) or not arms:
        _fail("arms: expected a non-empty list (none, cloud, reactive, or a policy name)")
    for a in arms:
        v = next((s for s in ("-isolated", "-central") if isinstance(a, str) and a.endswith(s)), "")
        b = a[:-len(v)] if v else a
        if v and b in ("none", "cloud"):
            _fail(f"arms: '{a}': arm {b} runs no agents, so it cannot be {v}")
        if b not in ARMS and not (isinstance(b, str) and paths.find(f"agent/policies/{b}.py").is_file()):
            _fail(f"arms: unknown arm '{a}' (none, cloud, reactive, or a file in agent/policies/, "
                  "optionally with the suffix -isolated or -central)")
        if v == "-central" and len({x["domain"] for x in apps}) > 1:
            _fail(f"arms: '{a}': a -central arm needs every app in one domain "
                  "(its agent then controls the whole cluster)")
        if a == "cloud" and not clouds:
            _fail("arms: 'cloud' needs a cloud node (topology.clouds >= 1)")
    if len(set(arms)) != len(arms):
        _fail("arms: duplicate arm")
    seeds = raw.get("seeds", [1])
    if not isinstance(seeds, list) or not seeds:
        _fail("seeds: expected a non-empty list of integers")
    for s in seeds:
        _int(s, "seeds", 0)
    if len(set(seeds)) != len(seeds):
        _fail("seeds: duplicate seed")

    if infra["backend"] == "existing":            # node mapping etc. need the resolved nodes
        from macon.infra import existing
        try:
            existing.config({"infra": infra, "nodes": nodes})
        except existing.InfraError as e:
            _fail(str(e))
    return {
        "name": name,
        "topology": dict({"ram_budget_mb": budget}, **design),
        "infra": infra,
        "images": images,
        "nodes": nodes,
        "domains": domains,
        "clouds": [n["name"] for n in nodes if n["tier"] == "cloud"],
        "apps": apps,
        "agents": agents,
        "arms": list(arms),
        "seeds": list(seeds),
        "path": os.path.abspath(path),
    }


def from_counts(fog, edges_per_fog, cloud, ram_budget_mb=infra_defaults.RAM_BUDGET_MB, infra=None,
                name="counts"):
    """Resolved scenario of a uniform hierarchy: what `make cluster-up FOG= EDGE_PER_FOG= CLOUD=`
    builds (fog-1..N with edges_per_fog edges each, cloud-1..M, design defaults).

    Same rules as the old Terraform variables: fog >= 1, edges_per_fog >= 1, cloud >= 0.
    """
    fog = _int(fog, "FOG", 1)
    edges_per_fog = _int(edges_per_fog, "EDGE_PER_FOG", 1)
    cloud = _int(cloud, "CLOUD", 0)
    raw = {"name": name,
           "topology": {"fogs": {f"fog-{i}": {"edges": edges_per_fog} for i in range(1, fog + 1)},
                        "clouds": cloud, "ram_budget_mb": _int(ram_budget_mb, "RAM_BUDGET_MB", 1)}}
    if infra:
        raw["infra"] = infra
    return resolve(raw, "Makefile")


def load(path):
    """Parse and validate a scenario file. Raises ScenarioError."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except OSError as e:
        raise ScenarioError(f"cannot read {path}: {e.strerror}") from None
    except yaml.YAMLError as e:
        raise ScenarioError(f"{path} is not valid YAML: {e}") from None
    if raw is None:
        raise ScenarioError(f"{path} is empty")
    return resolve(raw, path)
