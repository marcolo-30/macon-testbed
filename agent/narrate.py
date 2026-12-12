"""Plain-language sentence for an agent event (the "text" field of events.jsonl).

Grafana's MAS dashboard shows these sentences instead of raw event fields, so a
reader who does not know the protocol can follow what the agents did. Only events
worth reading get a sentence; the others return None.

Agents are named after what they manage (agent_d1 -> Agent d1, agent_a -> Agent A,
agent_cloud_1 -> Cloud agent cloud-1); nodes get their tier and, for edges, their
fog (edge-3 -> "edge-3 (edge under fog-2)"). No application or site vocabulary.
"""

PERFORMATIVE = {
    "cfp": "asks",
    "propose": "offers",
    "refuse": "declines",
    "accept-proposal": "accepts",
    "reject-proposal": "turns down",
    "inform": "confirms",
    "failure": "reports a failure to",
    "release": "frees",
}
REFUSE_REASON = {
    "no_capacity": "not enough free CPU",
    "kept_for_own_app": "it needs its own nodes right now",
    "tier_not_allowed": "its nodes are not allowed for this component",
    "origin_node": "the component already runs on that node",
    "no_cpu_metric": "it has no CPU measurement yet",
    "deadline_passed": "the request arrived too late",
    "no_offer_nodes": "it has no nodes to offer",
    "host_stopping": "it is shutting down",
}
RELEASE_REASON = {
    "released": "the component left",
    "rejected": "the offer was not chosen",
    "expired": "the offer was never confirmed",
    "failure": "the migration failed",
    "lease_expired": "the agent using it stopped renewing the contract",
    "component_gone": "the component is no longer running there",
    "component_moved": "the component moved elsewhere",
    "holder_stopped": "the agent using it stopped",
    "host_stopped": "this agent is stopping",
}
FAILURE_REASON = {
    "migration_failed": "the move failed",
    "reservation_expired": "the offer had already expired",
    "host_stopped": "it is stopping and cancels the reservation",
    "unknown_contract": "it has no contract for it",
    "component_gone": "the component is no longer running there, so the contract ends",
}


MESSAGE = {
    "cfp": "Request for a node",
    "propose": "Offer",
    "refuse": "Refusal",
    "accept-proposal": "Accepts offer",
    "reject-proposal": "Offer not chosen",
    "inform": "Confirms move",
    "failure": "Failure",
    "release": "Node freed",
}


def columns(kind, f, me, nodes):
    """Short fields for the Grafana tables: who, to whom, what (messages) and
    from/to node (migrations). Empty for other events."""
    if kind == "cnp_msg" and f.get("dir") == "out":
        b = f.get("body") or {}
        if b.get("result") == "renew":                   # lease keep-alive: not shown
            return {}
        message = MESSAGE.get(f.get("performative"), f.get("performative"))
        if b.get("event") == "capacity_freed":
            message = "Capacity freed"
        reason = b.get("reason")
        detail = (REFUSE_REASON.get(reason) or FAILURE_REASON.get(reason)
                  or RELEASE_REASON.get(reason) or reason or "")
        return {"who": me, "to_whom": agent_name(f.get("peer")),
                "message": message,
                "about": b.get("component") or "",
                "node": node_name(b.get("node"), nodes) if b.get("node") else "",
                "detail": detail}
    if kind in ("migration_done", "migration_failed"):
        return {"who": me, "about": f.get("component") or "",
                "from_node": node_name(f.get("origin"), nodes),
                "to_node": node_name(f.get("target"), nodes),
                "result": "done" if kind == "migration_done" else "FAILED"}
    return {}


def agent_name(jid):
    user = str(jid or "").split("@")[0]
    if user == "agent_cloud":
        return "Cloud agent"
    if user.startswith("agent_cloud_"):
        return "Cloud agent " + user[len("agent_"):].replace("_", "-")
    if user.startswith("agent_"):
        rest = user[len("agent_"):]
        return "Agent " + (rest.upper() if len(rest) == 1 else rest.replace("_", "-"))
    return user or "agent"


def node_name(node, nodes):
    """fog-2 -> 'fog-2 (fog)', edge-1 -> 'edge-1 (edge under fog-1)'."""
    if not node:
        return "?"
    info = (nodes or {}).get(node, {})
    tier = info.get("tier") or node.split("-")[0]

    if tier in ("cloud", "fog"):
        return f"{node} ({tier})"
    if tier == "edge":
        return f"{node} (edge under {info['parent']})" if info.get("parent") else f"{node} (edge)"
    return node


def describe(kind, f, me, nodes):
    """One sentence, or None for events not meant for readers."""
    n = lambda x: node_name(x, nodes)
    comp = f.get("component") or "the component"
    if kind == "cnp_msg":
        if f.get("dir") != "out":                   # each message once, by its sender
            return None
        p, peer, b = f.get("performative"), agent_name(f.get("peer")), f.get("body") or {}
        comp = b.get("component") or comp
        if p == "cfp":
            return (f"{me} asks {peer} for a node to run {comp} "
                    f"(needs about {b.get('demand_cores', 0):.1f} CPU cores)")
        if p == "propose":
            return (f"{me} offers {n(b.get('node'))} to {peer} for {comp} "
                    f"({b.get('free_cores', 0):.1f} free cores, covers {100 * b.get('fit', 0):.0f}% of the need)")
        if p == "refuse":
            why = REFUSE_REASON.get(b.get("reason"), b.get("reason"))
            return f"{me} declines {peer}'s request for {comp}: {why}"
        if p == "accept-proposal":
            return f"{me} accepts {peer}'s offer: {comp} will move to {n(b.get('node'))}"
        if p == "reject-proposal":
            if b.get("reason") == "initiator_stopped":
                return f"{me} is stopping and turns down {peer}'s offer of {n(b.get('node'))}"
            return f"{me} turns down {peer}'s offer of {n(b.get('node'))} (not chosen)"
        if p == "inform":
            if b.get("result") == "renew":           # lease keep-alive every few seconds
                return None
            if b.get("event") == "capacity_freed":
                return (f"{me} tells {peer} that {n(b.get('node'))} has room again "
                        f"({b.get('cores') or 0:.1f} cores freed)")
            return f"{me} confirms to {peer}: {comp} is now running on {n(b.get('node'))}"
        if p == "release":
            if b.get("reason") == "holder_stopped":
                return f"{me} is stopping and tells {peer} that it no longer needs {n(b.get('node'))}"
            if b.get("reason") == "component_moved":
                return f"{me} tells {peer} that {n(b.get('node'))} is free again ({comp} is no longer there)"
            return f"{me} tells {peer} that {n(b.get('node'))} is free again ({comp} left)"
        if p == "failure":
            why = b.get("reason")
            if why in ("host_stopped", "unknown_contract", "component_gone"):
                return f"{me} tells {peer} about {comp} on {n(b.get('node'))}: {FAILURE_REASON[why]}"
            return f"{me} tells {peer} that the move of {comp} failed"
        return f"{me} {PERFORMATIVE.get(p, p)} {peer}"
    if kind == "cnp_award":
        return (f"{me} chose {n(f.get('node'))}, offered by {agent_name(f.get('participant'))}, "
                f"for {comp} ({f.get('proposals')} offer(s), {f.get('refusals')} refusal(s), "
                f"decided in {1000 * (f.get('negotiation_s') or 0):.0f} ms)")
    if kind == "cnp_no_award":
        if f.get("reason") == "stopping":
            return f"{me} cancels its request for a node for {comp}: it is stopping"
        again = f" ({f['streak']} in a row: it will wait longer before asking again)" \
            if (f.get("streak") or 0) > 1 else ""
        return (f"{me} found no better node for {comp} ({f.get('proposals')} offer(s), "
                f"{f.get('refusals')} refusal(s)): it stays where it is{again}")
    if kind == "cnp_cfp_skipped":
        return (f"{me} does not ask the other agents for a node for {comp}: none of them "
                f"can offer a node other than {n(f.get('origin'))}")
    if kind == "cnp_occupied":
        restored = " (contract restored after a restart)" if f.get("adopted") else ""
        return f"{me}: {n(f.get('node'))} now hosts {agent_name(f.get('holder'))}'s {comp}{restored}"
    if kind == "cnp_contract_broken":
        c = f.get("contract") or {}
        why = FAILURE_REASON.get(f.get("reason"), f.get("reason"))
        return (f"{me}: the contract for {c.get('component', 'its component')} on "
                f"{n(c.get('node'))} with {agent_name(f.get('participant'))} ended ({why})")
    if kind == "cnp_shutdown":
        return (f"{me} is stopping: it gives back {len(f.get('released') or [])} node(s) it used, "
                f"cancels {len(f.get('failed') or [])} pending reservation(s) and "
                f"{len(f.get('rejected') or [])} open offer(s)")
    if kind == "cnp_release":
        if f.get("state") == "proposed" and f.get("reason") in ("rejected", "expired"):
            return None                              # an offer that was not taken: noise
        why = RELEASE_REASON.get(f.get("reason"), f.get("reason"))
        return f"{me}: {n(f.get('node'))} is free again ({why})"
    if kind == "migration_planned":
        how = " (agreed with another agent)" if f.get("via") == "contract-net" else ""
        why = f.get("summary") or "the policy asked for it"
        return f"{me} moves {comp} from {n(f.get('origin'))} to {n(f.get('target'))}{how}. Why: {why}"
    if kind == "migration_done":
        return f"{me} finished moving {comp} to {n(f.get('target'))} in {f.get('seconds') or 0:.0f} s"
    if kind == "migration_failed":
        return f"{me} could not move {comp} to {n(f.get('target'))}"
    if kind == "migration_deferred":                 # several apps: one move at a time
        return (f"{me} postpones moving {f.get('app')}'s {comp}: "
                f"{f.get('by')} moves first (one move at a time)")
    return None
