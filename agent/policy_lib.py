"""Helpers the agent offers to policies: what a policy may ask about the knowledge base.

A policy (policies/<name>.py) implements only the interface of the paper:
get_required_metrics(), should_migrate() and select_target_node(). These helpers
answer the questions most policies need, so each policy stays short and two
policies can share the same "where" and differ only in "when":

  demand(agent, comp)          CPU cores the component needs (offered load)
  free(agent, node)            free CPU cores on a node (after other agents' reservations)
  stay_free(agent, comp)       cores the component can use if it stays where it is
  score(agent, comp, node, f)  where-score of a node: fit - RTT - tier price
  best_node(agent, comp, ...)  best node of my domain, REMOTE (ask other agents) or None
  breach_if_moved(...)         does the demand fit on a node? (0 / 1)
  go_home_by_cost(...)         is going home cheaper than staying (migration included)?
  cores_on(agent, node)        cores the app's components use or will use on a node

An agent may manage several apps: `agent` is then the app's view (agent.App) and
free / stay_free / breach_if_moved also count the components of the agent's OTHER
apps on the node (agent.sibling_cores, built from cores_on), so two apps of one
agent do not plan onto the same free cores. With one app that term is 0.

All read agent.knowledge, filled by the Monitor with the policy's metrics plus the
agent's own (node_cpu_cores, link_rtt_ms). Names used here:
  demand_cores   {component: cores} or scalar: offered load (arrivals x CPU s per request)
  own_cpu_cores  {component: cores} or scalar: CPU the component's pod uses now
"""
import json
import os
import time

import cnp
import placement_cost

REMOTE = cnp.REMOTE
CAPACITY = {"rpi": 1.0, "gateway": 2.0, "vm": 4.0}     # cores per node profile (testbed defaults)
# A scenario with other profiles passes its {profile: cores} table (macon/agents.py), the same one Contract Net reads
CAPACITY.update(json.loads(os.environ.get("CNP_CAPACITY_CORES") or "{}"))
TIER_PRICE = {"edge": 1.0, "fog": 2.0, "cloud": 4.0}
WEIGHTS = {"w_rtt": 0.2, "w_cost": 0.25, "tier_cost": TIER_PRICE}


def k(agent, name, comp=None):
    """Knowledge value; for per-component metrics ({comp: v}) the component's one."""
    v = agent.knowledge.get(name)
    if isinstance(v, dict) and comp is not None:
        return v.get(comp)
    return v


def capacity(agent, node, table=CAPACITY):
    return float(table.get(agent.nodes.get(node, {}).get("profile"), 1.0))


def cpu(agent, node):
    return (agent.knowledge.get("node_cpu_cores") or {}).get(node) or 0.0


def rtt(agent, a, b):
    if a == b:
        return 0.0
    links = agent.knowledge.get("link_rtt_ms") or {}
    return links.get(f"{a}->{b}") or links.get(f"{b}->{a}") or 50.0


def tier(agent, node):
    return agent.nodes.get(node, {}).get("tier")


def domain(agent):
    """Nodes I may use without asking anyone (OFFER_NODES with Contract Net, else all)."""
    c = agent.cnp
    return list(c.offer_nodes) if c and c.offer_nodes else list(agent.nodes)


def own_cpu(agent, comp):
    v = k(agent, "own_cpu_cores", comp)
    return None if v is None else max(0.0, float(v))


def component_cores(agent, comp):
    """Cores a component uses or will use: a migrable one its offered load
    (demand_cores, no headroom) when measured, else (and for the others) its pod's CPU."""
    if agent.components.get(comp, {}).get("migrable"):
        v = k(agent, "demand_cores", comp)
        if v:
            return max(0.0, float(v))
    return own_cpu(agent, comp) or 0.0


def cores_on(agent, node):
    """Cores of this app's components placed on node (see component_cores)."""
    return sum(component_cores(agent, c) for c, n in agent.placement.items()
               if n == node and c in agent.components)


def others(agent, node):
    """Cores the agent's other apps use or will use on node (0 with one app)."""
    f = getattr(agent, "sibling_cores", None)
    return float(f(node)) if f else 0.0


def demand(agent, comp, headroom=1.1):
    """Cores the component needs: the offered load when the policy measures it
    (demand_cores), else what its pod uses now (an underestimate when saturated)."""
    v = k(agent, "demand_cores", comp)
    if not v:                                        # not measured (or no cpu_s in the app conf)
        v = own_cpu(agent, comp)
    if v is None:
        v = cpu(agent, agent.placement.get(comp))
    return max(0.1, float(v) * headroom)


def free(agent, node):
    """Free cores: capacity - max(measured CPU, other apps' components [+ hosted for
    other agents]) - pending reservations (- the Contract Net margin, my domain)."""
    c = agent.cnp
    extra = others(agent, node)
    if c and node in c.offer_nodes:
        return max(0.0, c.free_cores(node, extra))
    return max(0.0, capacity(agent, node) - max(cpu(agent, node), extra))


def stay_free(agent, comp):
    """Cores the component can use where it is: capacity minus everything else there."""
    here = agent.placement.get(comp)
    own = own_cpu(agent, comp)
    if own is None:
        return max(0.0, capacity(agent, here) - others(agent, here))
    return max(0.0, capacity(agent, here) - max(0.0, cpu(agent, here) - own, others(agent, here)))


def peers_of(agent, comp):
    nodes = [agent.placement.get(p) for p in agent.components[comp].get("peers", [])]
    return [n for n in nodes if n]


def score(agent, comp, node, free_cores, weights=WEIGHTS, fit_margin=1.3, need=None):
    """fit - w_rtt x mean RTT to the component's peers / 50 ms - w_cost x tier price / 4.
    fit = free cores / (demand x fit_margin), at most 1: a node earns a full fit only
    with room to spare, so one that fits just barely loses to one with headroom.
    need overrides the demand (cores), e.g. the load a policy expects rather than the measured one."""
    peers = peers_of(agent, comp)
    mean_rtt = sum(rtt(agent, node, p) for p in peers) / len(peers) if peers else 0.0
    fit = min(1.0, free_cores / ((need or demand(agent, comp)) * fit_margin))
    return cnp.score(fit, mean_rtt, tier(agent, node), weights)


def best_node(agent, comp, qos=None, qos_min=0.8, margin=0.05, local_min_fit=0.8,
              weights=WEIGHTS, cfp_backoff=(30.0, 2.0, 300.0), fit_margin=1.3, need=None, revisit_s=0.0):
    """Where to move comp: (node | REMOTE | None, scores).

    Candidates are the nodes of my domain allowed for the component (tiers) whose
    free CPU covers local_min_fit of the demand; they score with fit_margin (see score). Staying scores with the cores the
    component can use where it is; when QoS is below qos_min, staying cannot score
    a fit above the QoS (the node is evidently not enough, whatever the estimate);
    a policy that predicts a breach passes the QoS it expects (e.g. 1 - P(breach)),
    and may pass `need`, the cores it expects the component to need (default: demand).
    The best candidate must beat staying by `margin`. Otherwise REMOTE (the agent
    asks the other agents with Contract Net), unless no other agent can help or the
    last requests failed recently (backoff), then None (stay).
    A node the component left less than revisit_s ago is not a candidate, unless
    it is its home (no ping-pong between two nodes).
    """
    spec = agent.components[comp]
    here = agent.placement.get(comp)
    tiers = spec.get("tiers")
    need = need or demand(agent, comp)
    stay_fit = min(1.0, stay_free(agent, comp) / (need * fit_margin))
    if qos is not None and qos < qos_min:
        stay_fit = min(stay_fit, max(0.0, qos))
    peers = peers_of(agent, comp)
    stay_rtt = sum(rtt(agent, here, p) for p in peers) / len(peers) if peers else 0.0
    stay = cnp.score(stay_fit, stay_rtt, tier(agent, here), weights)
    scores = {here: stay}
    for node in domain(agent):
        if node == here or (tiers and tier(agent, node) not in tiers):
            continue
        left = (getattr(agent, "left", None) or {}).get(comp, {}).get(node)
        if revisit_s and left is not None and node != (agent.home or {}).get(comp) \
                and time.monotonic() - left < revisit_s:
            continue
        f = free(agent, node)
        if f / need < local_min_fit:
            continue
        scores[node] = score(agent, comp, node, f, weights, fit_margin, need)
    best = max(scores, key=scores.get)
    if best != here and scores[best] >= stay + margin:
        return best, scores

    c = agent.cnp
    if not (c and c.peers):
        return None, scores
    if not c.useful_peers(here, tiers):
        scores[REMOTE] = f"no other agent offers a node other than {here}"
        return None, scores
    base, factor, cap = cfp_backoff
    last = getattr(agent, "last_cfp", {}).get(comp, float("-inf"))
    key = getattr(agent, "cnp_key", None)
    ck = key(comp) if key else comp                 # <app>/<comp> with several apps
    if c.freed_at > last:
        c.streak[ck] = 0
    wait = cnp.backoff_s(c.streak.get(ck, 0), base, factor, cap) - (time.monotonic() - last)
    if wait > 0:
        scores[REMOTE] = f"asked recently ({c.streak.get(ck, 0)} without offer), next in {wait:.0f} s"
        return None, scores
    scores[REMOTE] = f"ask the other agents: demand {need:.2f} cores, score to beat {stay + margin:.3f}"
    agent.cfp_min_score = round(stay + margin, 3)
    return REMOTE, scores


def home_lent(agent, home):
    """True while another agent occupies my home node (I lent it with Contract Net)."""
    c = agent.cnp
    return bool(c and home in c.offer_nodes and c.reservations.cores(home, ("accepted", "occupied")) > 0)


def breach_if_moved(agent, comp, node, cores=None):
    """1 if the component's demand (or `cores`) would not fit in node's free CPU, else 0."""
    here = agent.placement.get(comp)
    used = cpu(agent, node) - ((own_cpu(agent, comp) or 0.0) if node == here else 0.0)
    need = demand(agent, comp, headroom=1.0) if cores is None else cores
    return 1.0 if need > capacity(agent, node) - max(0.0, used, others(agent, node)) else 0.0


def go_home_by_cost(agent, comp, home, p_here, p_home, horizon_s=30.0, w_slo=1.0, w_mig=10.0,
                    w_res=0.05, downtime_s=5.0, margin=0.0):
    """placement_cost.compare for comp running here vs at home (cores = its demand)."""
    here = agent.placement.get(comp)
    return placement_cost.compare(
        here={"price": TIER_PRICE.get(tier(agent, here), 1.0), "p_breach": p_here},
        home={"price": TIER_PRICE.get(tier(agent, home), 1.0), "p_breach": p_home},
        cores=demand(agent, comp, headroom=1.0), horizon_s=horizon_s, w_slo=w_slo, w_mig=w_mig,
        w_res=w_res, downtime_s=downtime_s, cost_margin=margin)
