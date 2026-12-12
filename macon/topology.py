"""Nodes, links and the Terraform inputs of a scenario.

The default tier and link profiles are read from infra/variables.tf, so there is
one source of truth for the design values. A scenario may override them
(topology.tier_profiles / link_profiles / per-node cpus, memory_mb, profile);
the resolved scenario then carries the effective values, and every function
here uses them. scripts/verify.sh receives the same values through
DESIGN_LINKS_JSON / DESIGN_NODES_JSON (verify_env).
"""
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VARIABLES_TF = REPO / "infra" / "variables.tf"

_TIER_RE = re.compile(r'^\s*(edge|fog|cloud)\s*=\s*\{\s*profile\s*=\s*"([^"]+)"\s*,\s*cpus\s*=\s*([0-9.]+)\s*,'
                      r'\s*memory_mb\s*=\s*([0-9]+)\s*\}', re.M)
_LINK_RE = re.compile(r'^\s*"([a-z-]+)"\s*=\s*\{\s*rtt_ms\s*=\s*([0-9.]+)\s*,\s*jitter_ms\s*=\s*([0-9.]+)\s*,'
                      r'\s*loss_pct\s*=\s*([0-9.]+)\s*(?:,\s*rate_mbit\s*=\s*([0-9.]+)\s*)?\}', re.M)
LINK_KEYS = ("edge-fog-same", "edge-fog-other", "edge-edge-same", "edge-edge-other",
             "fog-fog", "cloud-fog", "cloud-edge", "cloud-cloud")
TIERS = ("edge", "fog", "cloud")
NODE_FIELDS = ("profile", "cpus", "memory_mb")


def _num(s):
    f = float(s)
    return int(f) if f.is_integer() else f


def _block(text, var):
    start = text.index(f'variable "{var}"')
    end = text.find('\nvariable "', start + 1)
    return text[start:end if end > 0 else len(text)]


def tier_profiles(path=VARIABLES_TF):
    """{tier: {"profile", "cpus", "memory_mb"}} from the tier_profiles default."""
    found = {m[0]: {"profile": m[1], "cpus": _num(m[2]), "memory_mb": int(m[3])}
             for m in _TIER_RE.findall(_block(path.read_text(), "tier_profiles"))}
    missing = {"edge", "fog", "cloud"} - set(found)
    if missing:
        raise RuntimeError(f"{path}: tier_profiles default not understood (missing {', '.join(sorted(missing))})")
    return found


def link_profiles(path=VARIABLES_TF):
    """{relation: {"rtt_ms", "jitter_ms", "loss_pct", "rate_mbit"}} from the link_profiles default."""
    found = {m[0]: {"rtt_ms": _num(m[1]), "jitter_ms": _num(m[2]), "loss_pct": _num(m[3]),
                    "rate_mbit": _num(m[4] or 0)}
             for m in _LINK_RE.findall(_block(path.read_text(), "link_profiles"))}
    missing = set(LINK_KEYS) - set(found)
    if missing:
        raise RuntimeError(f"{path}: link_profiles default not understood (missing {', '.join(sorted(missing))})")
    return found


def relation(a, b):
    """Link profile key of two nodes, as in infra/main.tf (group = own fog for edges and fogs)."""
    def group(n):
        return n["parent"] if n["tier"] == "edge" else (n["name"] if n["tier"] == "fog" else "")
    tiers = "-".join(sorted([a["tier"], b["tier"]]))
    if tiers in ("edge-edge", "edge-fog"):
        return f"{tiers}-{'same' if group(a) == group(b) else 'other'}"
    return tiers


def effective_tiers(scenario):
    """The scenario's tier profiles (the variables.tf defaults when it has none)."""
    return scenario.get("topology", {}).get("tier_profiles") or tier_profiles()


def effective_links(scenario):
    """The scenario's link profiles (the variables.tf defaults when it has none)."""
    return scenario.get("topology", {}).get("link_profiles") or link_profiles()


def node_profile(scenario, node, tiers=None):
    """{"profile", "cpus", "memory_mb"} of one node: its own values, else its tier's."""
    tp = (tiers or effective_tiers(scenario))[node["tier"]]
    return {k: node.get(k, tp[k]) for k in NODE_FIELDS}


def overrides(scenario):
    """What differs from the infra/variables.tf defaults: (tiers?, links?, [nodes with own values])."""
    tiers = effective_tiers(scenario)
    custom = [n["name"] for n in scenario["nodes"]
              if node_profile(scenario, n, tiers) != {k: tiers[n["tier"]][k] for k in NODE_FIELDS}]
    return tiers != tier_profiles(), effective_links(scenario) != link_profiles(), custom


def is_default(scenario):
    t, l, custom = overrides(scenario)
    return not (t or l or custom)


def capacity_cores(scenario):
    """{profile: cpus} of the scenario's nodes (a profile name means one CPU quota)."""
    return {p["profile"]: p["cpus"] for p in (node_profile(scenario, n) for n in scenario["nodes"])}


def links(scenario):
    """Every unordered pair of workers (in worker order) with its relation and design profile."""
    profiles = effective_links(scenario)
    nodes = scenario["nodes"]
    out = []
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            key = relation(a, b)
            out.append(dict({"a": a["name"], "b": b["name"], "relation": key}, **profiles[key]))
    return out


def ram_mb(scenario):
    tiers = effective_tiers(scenario)
    return sum(node_profile(scenario, n, tiers)["memory_mb"] for n in scenario["nodes"])


def workers(scenario):
    """The infra `workers` list: same order and fields as the generated one (edge-1 = agent-0)."""
    tiers = effective_tiers(scenario)
    out = []
    for n in scenario["nodes"]:
        p = node_profile(scenario, n, tiers)
        out.append({"name": n["name"], "tier": n["tier"], "profile": p["profile"], "cpus": p["cpus"],
                    "memory": f"{p['memory_mb']}m", "parent": n["parent"] or ""})
    return out


def edges_per_fog(scenario):
    """{fog: number of edges}."""
    counts = {n["name"]: 0 for n in scenario["nodes"] if n["tier"] == "fog"}
    for n in scenario["nodes"]:
        if n["tier"] == "edge":
            counts[n["parent"]] += 1
    return counts


def make_vars(scenario):
    """Make variables for `make cluster-up` / `make verify` (override local.mk).

    A uniform hierarchy (every fog with the same number >= 1 of edges) with the
    default design values maps to the counts alone, exactly like a hand-typed
    `make cluster-up FOG=...`. Any other topology also needs the explicit
    workers list (tf_env; the counts are then only placeholders that pass the
    variable validation); other design values add their own TF_VAR_* (extra_env).
    Returns (vars, counts_only): counts_only False = also pass extra_env(scenario).
    """
    counts = edges_per_fog(scenario)
    per_fog = set(counts.values())
    uniform = len(per_fog) == 1 and min(per_fog) >= 1
    return {
        "FOG": str(len(counts)),
        "EDGE_PER_FOG": str(per_fog.pop() if uniform else 1),
        "CLOUD": str(len(scenario["clouds"])),
        "RAM_BUDGET_MB": str(scenario["topology"]["ram_budget_mb"]),
    }, not extra_env(scenario)


# TF_VAR_* that a scenario may set besides the counts (cleared from the caller's
# environment before running make / terraform, so a stale export never leaks in)
EXTRA_TF_VARS = ("TF_VAR_workers", "TF_VAR_tier_profiles", "TF_VAR_link_profiles")


def _json(v):
    return json.dumps(v, separators=(",", ":"), sort_keys=True)


def extra_env(scenario):
    """TF_VAR_* beyond the counts: profiles that differ from the defaults (all tiers /
    relations filled) and the explicit workers list (uneven fogs or per-node values)."""
    tiers_changed, links_changed, custom = overrides(scenario)
    counts = set(edges_per_fog(scenario).values())
    env = {}
    if tiers_changed:
        env["TF_VAR_tier_profiles"] = _json(effective_tiers(scenario))
    if links_changed:
        env["TF_VAR_link_profiles"] = _json(effective_links(scenario))
    if custom or not (len(counts) == 1 and min(counts) >= 1):
        env["TF_VAR_workers"] = json.dumps(workers(scenario), separators=(",", ":"))
    return env


def tf_env(scenario):
    """Environment for terraform -chdir=infra (TF_VAR_*), equivalent to make_vars."""
    mv, _ = make_vars(scenario)
    env = {
        "TF_VAR_fog_count": mv["FOG"],
        "TF_VAR_edges_per_fog": mv["EDGE_PER_FOG"],
        "TF_VAR_cloud_count": mv["CLOUD"],
        "TF_VAR_ram_budget_mb": mv["RAM_BUDGET_MB"],
    }
    env.update(extra_env(scenario))
    return env


def verify_env(scenario):
    """Environment of scripts/verify.sh: design RTT per relation and per-node expectations."""
    tiers = effective_tiers(scenario)
    nodes = {}
    for n in scenario["nodes"]:
        p = node_profile(scenario, n, tiers)
        nodes[n["name"]] = {"tier": n["tier"], "parent": n["parent"] or "", "profile": p["profile"],
                            "cpus": p["cpus"], "memory_mb": p["memory_mb"]}
    return {"DESIGN_LINKS_JSON": _json({k: v["rtt_ms"] for k, v in effective_links(scenario).items()}),
            "DESIGN_NODES_JSON": json.dumps(nodes, separators=(",", ":"))}


def live_diff(scenario, live_nodes):
    """Differences between the scenario workers and the live cluster.

    live_nodes: {k3d node name: {"name", "tier", "parent"}} from the continuum/* labels,
    optionally with "profile" (label) and "cpus" / "memory_mb" (container limits):
    those are compared only when present. Link profiles are not visible here.
    Returns a list of human-readable differences (empty = same topology).
    """
    diffs = []
    tiers = effective_tiers(scenario)
    want = {f"k3d-continuum-agent-{i}": n for i, n in enumerate(scenario["nodes"])}
    for k in sorted(set(want) | set(live_nodes), key=lambda s: int(s.rsplit("-", 1)[1])):
        w, have = want.get(k), live_nodes.get(k)
        wt = (w["name"], w["tier"], w["parent"] or "") if w else None
        ht = (have["name"], have["tier"], have["parent"] or "") if have else None
        if wt != ht:
            fmt = (lambda t: "absent" if t is None else f"{t[0]} ({t[1]}{', parent ' + t[2] if t[2] else ''})")
            diffs.append(f"{k}: live {fmt(ht)} -> scenario {fmt(wt)}")
            continue
        if not w:
            continue
        p = node_profile(scenario, w, tiers)
        for field in NODE_FIELDS:
            if have.get(field) is not None and have[field] != p[field]:
                diffs.append(f"{k}: {w['name']} {field} live {have[field]} -> scenario {p[field]}")
    return diffs
