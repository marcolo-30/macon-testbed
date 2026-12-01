"""Nodes, links and the Terraform inputs of a scenario.

The tier and link profiles are read from the defaults in infra/variables.tf, so
there is one source of truth for the design values (scripts/verify.sh still
keeps its own copy of the RTT table).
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


def links(scenario):
    """Every unordered pair of workers (in worker order) with its relation and design profile."""
    profiles = link_profiles()
    nodes = scenario["nodes"]
    out = []
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            key = relation(a, b)
            out.append(dict({"a": a["name"], "b": b["name"], "relation": key}, **profiles[key]))
    return out


def ram_mb(scenario):
    profiles = tier_profiles()
    return sum(profiles[n["tier"]]["memory_mb"] for n in scenario["nodes"])


def workers(scenario):
    """The infra `workers` list: same order and fields as the generated one (edge-1 = agent-0)."""
    profiles = tier_profiles()
    return [{"name": n["name"], "tier": n["tier"], "profile": profiles[n["tier"]]["profile"],
             "cpus": profiles[n["tier"]]["cpus"], "memory": f"{profiles[n['tier']]['memory_mb']}m",
             "parent": n["parent"] or ""}
            for n in scenario["nodes"]]


def edges_per_fog(scenario):
    """{fog: number of edges}."""
    counts = {n["name"]: 0 for n in scenario["nodes"] if n["tier"] == "fog"}
    for n in scenario["nodes"]:
        if n["tier"] == "edge":
            counts[n["parent"]] += 1
    return counts


def make_vars(scenario):
    """Make variables for `make cluster-up` / `make verify` (override local.mk).

    A uniform hierarchy (every fog with the same number >= 1 of edges) maps to
    the counts alone, exactly like a hand-typed `make cluster-up FOG=...`. Any
    other topology also needs the explicit workers list (tf_env); the counts
    are then only placeholders that pass the variable validation.
    """
    counts = edges_per_fog(scenario)
    per_fog = set(counts.values())
    uniform = len(per_fog) == 1 and min(per_fog) >= 1
    return {
        "FOG": str(len(counts)),
        "EDGE_PER_FOG": str(per_fog.pop() if uniform else 1),
        "CLOUD": str(len(scenario["clouds"])),
        "RAM_BUDGET_MB": str(scenario["topology"]["ram_budget_mb"]),
    }, uniform


def tf_env(scenario):
    """Environment for terraform -chdir=infra (TF_VAR_*), equivalent to make_vars."""
    mv, uniform = make_vars(scenario)
    env = {
        "TF_VAR_fog_count": mv["FOG"],
        "TF_VAR_edges_per_fog": mv["EDGE_PER_FOG"],
        "TF_VAR_cloud_count": mv["CLOUD"],
        "TF_VAR_ram_budget_mb": mv["RAM_BUDGET_MB"],
    }
    if not uniform:
        env["TF_VAR_workers"] = json.dumps(workers(scenario), separators=(",", ":"))
    return env


def live_diff(scenario, live_nodes):
    """Differences between the scenario workers and the live cluster.

    live_nodes: {k3d node name: {"name", "tier", "parent"}} from the continuum/* labels.
    Returns a list of human-readable differences (empty = same topology).
    """
    diffs = []
    want = {f"k3d-continuum-agent-{i}": n for i, n in enumerate(scenario["nodes"])}
    for k in sorted(set(want) | set(live_nodes), key=lambda s: int(s.rsplit("-", 1)[1])):
        w, have = want.get(k), live_nodes.get(k)
        wt = (w["name"], w["tier"], w["parent"] or "") if w else None
        ht = (have["name"], have["tier"], have["parent"] or "") if have else None
        if wt != ht:
            fmt = (lambda t: "absent" if t is None else f"{t[0]} ({t[1]}{', parent ' + t[2] if t[2] else ''})")
            diffs.append(f"{k}: live {fmt(ht)} -> scenario {fmt(wt)}")
    return diffs
