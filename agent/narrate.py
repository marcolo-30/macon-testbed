"""Plain-language sentence for an agent event (the "text" field of events.jsonl).

Grafana's MAS dashboard shows these sentences instead of raw event fields, so a
reader who does not know the protocol can follow what the agents did. Only events
worth reading get a sentence; the others return None.

Agents are named after what they manage (agent_a -> Hospital A, agent_cloud ->
Cloud); nodes get their role (fog-2 -> "fog-2 (Hospital B server)").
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
}
RELEASE_REASON = {
    "released": "the component left",
    "rejected": "the offer was not chosen",
    "expired": "the offer was never confirmed",
    "failure": "the migration failed",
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
        return {"who": me, "to_whom": agent_name(f.get("peer")),
                "message": MESSAGE.get(f.get("performative"), f.get("performative")),
                "about": b.get("component") or "",
                "node": node_name(b.get("node"), nodes) if b.get("node") else "",
                "detail": REFUSE_REASON.get(b.get("reason"), b.get("reason") or "")}
    if kind in ("migration_done", "migration_failed"):
        return {"who": me, "about": f.get("component") or "",
                "from_node": node_name(f.get("origin"), nodes),
                "to_node": node_name(f.get("target"), nodes),
                "result": "done" if kind == "migration_done" else "FAILED"}
    return {}


def agent_name(jid):
    user = str(jid or "").split("@")[0]
    if user.startswith("agent_") and len(user) == len("agent_") + 1:
        return "Hospital " + user[-1].upper()
    if user == "agent_cloud":
        return "Cloud"
    return user or "agent"


def node_name(node, nodes):
    """fog-2 -> 'fog-2 (Hospital B server)', edge-1 -> 'edge-1 (Hospital A device)'."""
    if not node:
        return "?"
    info = (nodes or {}).get(node, {})
    tier = info.get("tier") or node.split("-")[0]

    def hospital(fog):
        try:
            return "Hospital " + chr(ord("A") + int(fog.split("-")[1]) - 1)
        except (IndexError, ValueError):
            return fog
    if tier == "cloud":
        return f"{node} (cloud)"
    if tier == "fog":
        return f"{node} ({hospital(node)} server)"
    if tier == "edge" and info.get("parent"):
        return f"{node} ({hospital(info['parent'])} device)"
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
            return f"{me} turns down {peer}'s offer of {n(b.get('node'))} (not chosen)"
        if p == "inform":
            return f"{me} confirms to {peer}: {comp} is now running on {n(b.get('node'))}"
        if p == "release":
            return f"{me} tells {peer} that {n(b.get('node'))} is free again ({comp} left)"
        if p == "failure":
            return f"{me} tells {peer} that the move of {comp} failed"
        return f"{me} {PERFORMATIVE.get(p, p)} {peer}"
    if kind == "cnp_award":
        return (f"{me} chose {n(f.get('node'))}, offered by {agent_name(f.get('participant'))}, "
                f"for {comp} ({f.get('proposals')} offer(s), {f.get('refusals')} refusal(s), "
                f"decided in {1000 * (f.get('negotiation_s') or 0):.0f} ms)")
    if kind == "cnp_no_award":
        return (f"{me} found no better node for {comp} ({f.get('proposals')} offer(s), "
                f"{f.get('refusals')} refusal(s)): it stays where it is")
    if kind == "cnp_occupied":
        return f"{me}: {n(f.get('node'))} now hosts {agent_name(f.get('holder'))}'s {comp}"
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
    return None
