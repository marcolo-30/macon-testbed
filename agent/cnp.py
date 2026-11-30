"""FIPA Contract Net between MACON agents (peer to peer, one cluster).

An initiator (a site agent whose component does not fit in its own site)
sends a CFP to its peers; each peer (participant) answers PROPOSE with one of
the nodes it is responsible for, reserving that capacity for a TTL, or REFUSE.
The initiator accepts the best proposal, rejects the others, migrates, and
then informs the host (INFORM done / FAILURE). The host keeps the capacity as
occupied until the initiator sends RELEASE (the component left that node).

Every agent can play both roles. A hierarchical variant (a "continuum"
manager that forwards CFPs to the agents below it and answers on their
behalf) can reuse the same messages: it is a participant towards its caller
and an initiator towards its children.

The first part of this file is pure logic (reservation table, free capacity,
proposal building, selection), testable without XMPP. The second part wires
it to SPADE behaviours. `log` is the agent's log_event(kind, **fields).
"""
import asyncio
import functools
import json
import operator
import os
import time
import uuid

from spade.behaviour import CyclicBehaviour, PeriodicBehaviour
from spade.message import Message
from spade.template import Template

PROTOCOL = "fipa-contract-net"
ONTOLOGY = "macon-placement"
REMOTE = "@cnp"   # target returned by a policy: "negotiate a node outside my site"

# Performatives by direction. "release" is a testbed extension (not FIPA):
# the initiator ends a contract whose component has left the host's node.
TO_PARTICIPANT = ("cfp", "accept-proposal", "reject-proposal", "inform", "failure", "release")
TO_INITIATOR = ("propose", "refuse", "failure")

DEFAULT_CAPACITY = {"rpi": 1.0, "gateway": 2.0, "vm": 4.0}
DEFAULT_WEIGHTS = {"w_rtt": 0.2, "w_cost": 0.25,
                   "tier_cost": {"edge": 1.0, "fog": 2.0, "cloud": 4.0}}


# --- Pure logic ---------------------------------------------------------------

class Reservations:
    """Capacity this participant promised, keyed by conversation id.

    state: proposed (TTL) -> accepted (longer TTL, migration running)
           -> occupied (no TTL, until RELEASE). Expired or rejected = removed.
    """

    def __init__(self):
        self.items = {}

    def add(self, conv, node, cores, holder, component, ttl_s, now):
        self.items[conv] = {"node": node, "cores": cores, "holder": holder,
                            "component": component, "state": "proposed",
                            "expires": now + ttl_s}
        return self.items[conv]

    def accept(self, conv, ttl_s, now):
        r = self.items.get(conv)
        if not r or r["state"] != "proposed" or r["expires"] < now:
            return None
        r["state"], r["expires"] = "accepted", now + ttl_s
        return r

    def occupy(self, conv):
        r = self.items.get(conv)
        if not r or r["state"] != "accepted":
            return None
        r["state"], r["expires"] = "occupied", None
        return r

    def drop(self, conv):
        return self.items.pop(conv, None)

    def expire(self, now):
        """Remove and return [(conv, item)] whose TTL is over."""
        gone = [(c, r) for c, r in self.items.items()
                if r["expires"] is not None and r["expires"] < now]
        for c, _ in gone:
            del self.items[c]
        return gone

    def cores(self, node, states):
        return sum(r["cores"] for r in self.items.values()
                   if r["node"] == node and r["state"] in states)


def free_cores(capacity, measured, occupied, pending, margin):
    """Capacity left for a new component.

    measured: CPU in use now (Prometheus); occupied: components hosted for
    others (already counted in measured once they run, hence the max);
    pending: promised but not running yet (proposed or accepted).
    """
    return capacity - max(measured, occupied) - pending - margin


def score(fit, rtt_ms, tier, weights):
    """Same where-score as qos_threshold: fit - w_rtt*RTT/50 ms - w_cost*tier cost/4."""
    cost = float(weights["tier_cost"].get(tier, 1.0))
    return round(fit - float(weights["w_rtt"]) * rtt_ms / 50.0
                 - float(weights["w_cost"]) * cost / 4.0, 3)


def build_proposal(cfp, candidates, min_fit, weights=DEFAULT_WEIGHTS):
    """Pick the node to offer for a CFP. Returns (proposal | None, refuse reason).

    candidates: [{node, tier, profile, capacity, measured, occupied, pending,
                  rtt_peers_ms, rtt_origin_ms}] for the nodes this participant offers.
    """
    demand = max(0.1, float(cfp["demand_cores"]))
    tiers = cfp.get("tiers")
    best, reason = None, "no_offer_nodes"
    for c in candidates:
        if c["node"] == cfp.get("origin"):
            reason = "origin_node"
            continue
        if tiers and c["tier"] not in tiers:
            reason = "tier_not_allowed"
            continue
        if c["measured"] is None:
            reason = "no_cpu_metric"
            continue
        free = free_cores(c["capacity"], c["measured"], c["occupied"], c["pending"], c["margin"])
        fit = min(1.0, max(0.0, free) / demand)
        if fit < min_fit:
            reason = "no_capacity"
            continue
        s = score(fit, c["rtt_peers_ms"], c["tier"], weights)
        if best is None or s > best["local_score"]:
            best = {"node": c["node"], "tier": c["tier"], "profile": c["profile"],
                    "capacity_cores": c["capacity"], "measured_cores": round(c["measured"], 3),
                    "reserved_cores": round(c["occupied"] + c["pending"], 3),
                    "free_cores": round(free, 3), "fit": round(fit, 3),
                    "rtt_peers_ms": c["rtt_peers_ms"], "rtt_origin_ms": c["rtt_origin_ms"],
                    "local_score": s}
    return (best, None) if best else (None, reason)


def select(proposals, weights, min_score, now):
    """Best proposal by the initiator's where-score. Returns (sender | None, scores).

    proposals: {sender: PROPOSE body}. Proposals whose reservation has already
    expired, or that do not beat min_score (e.g. staying + margin), lose.
    """
    scores = {s: score(p["fit"], p.get("rtt_peers_ms") or 50.0, p["tier"], weights)
              for s, p in proposals.items() if p.get("reserved_until", now + 1) > now}
    if not scores:
        return None, scores
    best = max(scores, key=scores.get)
    if min_score is not None and scores[best] < min_score:
        return None, scores
    return best, scores


def bare(jid):
    return str(jid).split("/")[0]


# --- SPADE wiring -------------------------------------------------------------

def template(role, performatives):
    """Messages of this protocol sent by `role`, with one of the performatives."""
    parts = [Template(metadata={"protocol": PROTOCOL, "cnp_role": role, "performative": p})
             for p in performatives]
    return functools.reduce(operator.or_, parts)


class ContractNet:
    """Contract Net roles of one agent.

    The agent must provide `nodes` ({name: {tier, profile, ...}}), `knowledge`
    (metrics, read with cpu_metric / rtt_metric), and optionally
    `policy.can_offer(node)` to keep a node for its own application.
    """

    def __init__(self, agent, log, peers=(), offer_nodes=(), ttl_s=20.0, accept_ttl_s=240.0,
                 cfp_timeout_s=3.0, margin_cores=0.2, min_fit=1.0, capacity=None,
                 cpu_metric="node_cpu_cores", rtt_metric="link_rtt_ms"):
        self.agent = agent
        self.log = log
        self.me = bare(agent.jid)
        self.peers = [p for p in peers if p and p != self.me]
        self.offer_nodes = list(offer_nodes)
        self.ttl_s, self.accept_ttl_s, self.cfp_timeout_s = ttl_s, accept_ttl_s, cfp_timeout_s
        self.margin_cores, self.min_fit = margin_cores, min_fit
        self.capacity = capacity or DEFAULT_CAPACITY
        self.cpu_metric, self.rtt_metric = cpu_metric, rtt_metric
        self.reservations = Reservations()   # participant side
        self.inbox = {}                      # initiator side: conv -> Queue of replies
        self.contracts = {}                  # initiator side: conv -> {component, node, participant, state}

    @classmethod
    def from_env(cls, agent, log):
        """None unless PEERS or OFFER_NODES is set (single-agent runs stay unchanged)."""
        env = os.environ.get
        split = lambda v: [x.strip() for x in (v or "").split(",") if x.strip()]
        peers, offer = split(env("PEERS")), split(env("OFFER_NODES"))
        if not peers and not offer:
            return None
        capacity = json.loads(env("CNP_CAPACITY_CORES") or "null")
        return cls(agent, log, peers=peers, offer_nodes=offer,
                   ttl_s=float(env("CNP_TTL_S", "20")),
                   accept_ttl_s=float(env("CNP_ACCEPT_TTL_S", "240")),
                   cfp_timeout_s=float(env("CNP_CFP_TIMEOUT_S", "3")),
                   margin_cores=float(env("CNP_MARGIN_CORES", "0.2")),
                   min_fit=float(env("CNP_MIN_FIT", "1.0")),
                   capacity=capacity)

    def start(self):
        self.agent.add_behaviour(ParticipantBehaviour(self),
                                 template("initiator", TO_PARTICIPANT))
        self.agent.add_behaviour(InitiatorBehaviour(self),
                                 template("participant", TO_INITIATOR))
        self.agent.add_behaviour(SweepBehaviour(self, period=1))
        self.log("cnp_started", peers=self.peers, offer_nodes=self.offer_nodes,
                 ttl_s=self.ttl_s, accept_ttl_s=self.accept_ttl_s,
                 cfp_timeout_s=self.cfp_timeout_s, margin_cores=self.margin_cores,
                 min_fit=self.min_fit)

    # --- knowledge ---------------------------------------------------------------
    def node_capacity(self, node):
        profile = self.agent.nodes.get(node, {}).get("profile")
        return float(self.capacity.get(profile, 1.0))

    def measured(self, node):
        return (self.agent.knowledge.get(self.cpu_metric) or {}).get(node)

    def rtt(self, a, b):
        if not a or not b or a == b:
            return 0.0
        links = self.agent.knowledge.get(self.rtt_metric) or {}
        return links.get(f"{a}->{b}") or links.get(f"{b}->{a}") or 50.0

    def free_cores(self, node):
        """Free cores on one of my nodes, after reservations (for local decisions too)."""
        r = self.reservations
        return free_cores(self.node_capacity(node), self.measured(node) or 0.0,
                          r.cores(node, ("occupied",)), r.cores(node, ("proposed", "accepted")),
                          self.margin_cores)

    def candidates(self, cfp):
        peers = cfp.get("peer_nodes") or []
        out = []
        for node in self.offer_nodes:
            info = self.agent.nodes.get(node)
            if not info:
                continue
            r = self.reservations
            out.append({
                "node": node, "tier": info.get("tier"), "profile": info.get("profile"),
                "capacity": self.node_capacity(node), "measured": self.measured(node),
                "occupied": r.cores(node, ("occupied",)),
                "pending": r.cores(node, ("proposed", "accepted")),
                "margin": self.margin_cores,
                "rtt_peers_ms": round(sum(self.rtt(node, p) for p in peers) / len(peers), 1)
                if peers else 0.0,
                "rtt_origin_ms": round(self.rtt(node, cfp.get("origin")), 1),
            })
        return out

    # --- messaging ---------------------------------------------------------------
    async def send(self, behaviour, to, performative, conv, body, role):
        msg = Message(to=to, body=json.dumps(body), thread=conv,
                      metadata={"protocol": PROTOCOL, "performative": performative,
                                "conversation_id": conv, "ontology": ONTOLOGY,
                                "language": "json", "cnp_role": role})
        await behaviour.send(msg)
        self.log("cnp_msg", dir="out", performative=performative, conv=conv,
                 peer=to, role=role, body=body)

    def received(self, msg):
        body = json.loads(msg.body or "{}")
        performative = msg.get_metadata("performative")
        conv = msg.get_metadata("conversation_id") or msg.thread
        sender = bare(msg.sender)
        self.log("cnp_msg", dir="in", performative=performative, conv=conv,
                 peer=sender, role=msg.get_metadata("cnp_role"), body=body)
        return performative, conv, sender, body

    def release_logged(self, conv, item, reason):
        if item:
            self.log("cnp_release", conv=conv, reason=reason, node=item["node"],
                     cores=item["cores"], holder=item["holder"], component=item["component"],
                     state=item["state"])

    # --- initiator ---------------------------------------------------------------
    async def negotiate(self, behaviour, request):
        """Run one Contract Net round. Returns the awarded node or None.

        request: {component, demand_cores, state_mib, tiers, origin, peer_nodes,
                  weights, min_score}. Called from a behaviour (Plan); the
        replies arrive through InitiatorBehaviour, so receiving is not blocked.
        """
        if not self.peers:
            return None
        component = request["component"]
        conv = f"{self.agent.name}-{component}-{uuid.uuid4().hex[:8]}"
        started = time.monotonic()
        deadline = time.time() + self.cfp_timeout_s
        queue = self.inbox[conv] = asyncio.Queue()
        cfp = {k: request.get(k) for k in
               ("component", "demand_cores", "state_mib", "tiers", "origin", "peer_nodes")}
        cfp["deadline"] = deadline
        self.log("cnp_cfp_start", conv=conv, component=component, peers=self.peers, cfp=cfp)
        replies = {}
        try:
            for peer in self.peers:
                await self.send(behaviour, peer, "cfp", conv, cfp, "initiator")
            while len(replies) < len(self.peers):
                left = deadline - time.time()
                if left <= 0:
                    break
                try:
                    performative, sender, body = await asyncio.wait_for(queue.get(), left)
                except asyncio.TimeoutError:
                    break
                replies[sender] = (performative, body)
        finally:
            del self.inbox[conv]

        proposals = {s: b for s, (p, b) in replies.items() if p == "propose"}
        weights = {**DEFAULT_WEIGHTS, **(request.get("weights") or {})}
        best, scores = select(proposals, weights, request.get("min_score"), time.time())
        for sender, body in proposals.items():
            if sender == best:
                await self.send(behaviour, sender, "accept-proposal", conv,
                                {"node": body["node"], "component": component}, "initiator")
            else:
                await self.send(behaviour, sender, "reject-proposal", conv,
                                {"node": body["node"], "component": component,
                                 "reason": "not_selected"}, "initiator")
        summary = dict(conv=conv, component=component, scores=scores,
                       proposals=len(proposals), refusals=len(replies) - len(proposals),
                       missing=[p for p in self.peers if p not in replies],
                       negotiation_s=round(time.monotonic() - started, 3),
                       min_score=request.get("min_score"))
        if not best:
            self.log("cnp_no_award", **summary)
            return None
        node = proposals[best]["node"]
        self.contracts[conv] = {"component": component, "node": node,
                                "participant": best, "state": "accepted"}
        self.log("cnp_award", participant=best, node=node, **summary)
        return node

    async def after_migration(self, behaviour, component, origin, target, ok):
        """Execute hook: INFORM/FAILURE for the new contract, RELEASE for the old one."""
        for conv, c in list(self.contracts.items()):
            if c["component"] != component:
                continue
            if c["state"] == "accepted" and c["node"] == target:
                if ok:
                    c["state"] = "active"
                    await self.send(behaviour, c["participant"], "inform", conv,
                                    {"result": "done", "node": target, "component": component},
                                    "initiator")
                else:
                    del self.contracts[conv]
                    await self.send(behaviour, c["participant"], "failure", conv,
                                    {"node": target, "component": component,
                                     "reason": "migration_failed"}, "initiator")
            elif c["state"] == "active" and c["node"] == origin and ok:
                del self.contracts[conv]
                await self.send(behaviour, c["participant"], "release", conv,
                                {"node": origin, "component": component}, "initiator")


class ParticipantBehaviour(CyclicBehaviour):
    """CFP, ACCEPT/REJECT, INFORM, FAILURE and RELEASE from initiators.

    One message at a time: concurrent CFPs see each other's reservations,
    so a node is never promised twice.
    """

    def __init__(self, cnp):
        super().__init__()
        self.cnp = cnp

    async def run(self):
        msg = await self.receive(timeout=5)
        if not msg:
            return
        cnp = self.cnp
        try:
            performative, conv, sender, body = cnp.received(msg)
        except ValueError as e:
            print(f"[CNP] ⚠️  Bad message: {e!r}")
            return
        now = time.time()
        for c, item in cnp.reservations.expire(now):
            cnp.release_logged(c, item, "expired")
        res = cnp.reservations.items.get(conv)
        mine = res is not None and res["holder"] == sender

        if performative == "cfp":
            await self.on_cfp(conv, sender, body, now)
        elif performative == "accept-proposal":
            if mine and cnp.reservations.accept(conv, cnp.accept_ttl_s, now):
                cnp.log("cnp_reserve", conv=conv, state="accepted", node=res["node"],
                        cores=res["cores"], holder=sender, component=res["component"])
            else:
                await cnp.send(self, sender, "failure", conv,
                               {"reason": "reservation_expired", **body}, "participant")
        elif performative == "inform" and mine and body.get("result") == "done":
            if cnp.reservations.occupy(conv):
                cnp.log("cnp_occupied", conv=conv, node=res["node"], cores=res["cores"],
                        holder=sender, component=res["component"])
        elif performative in ("reject-proposal", "failure", "release") and mine:
            reason = {"reject-proposal": "rejected", "failure": "failure",
                      "release": "released"}[performative]
            cnp.release_logged(conv, cnp.reservations.drop(conv), reason)

    async def on_cfp(self, conv, sender, cfp, now):
        cnp = self.cnp
        if cfp.get("deadline") and cfp["deadline"] < now:
            proposal, reason = None, "deadline_passed"
        else:
            can_offer = getattr(getattr(cnp.agent, "policy", None), "can_offer", None)
            candidates = cnp.candidates(cfp)
            kept = [c for c in candidates if can_offer and not can_offer(c["node"])]
            candidates = [c for c in candidates if c not in kept]
            proposal, reason = build_proposal(cfp, candidates, cnp.min_fit)
            if not proposal and kept and reason == "no_offer_nodes":
                reason = "kept_for_own_app"
        if not proposal:
            await cnp.send(self, sender, "refuse", conv,
                           {"reason": reason, "component": cfp.get("component")}, "participant")
            return
        r = cnp.reservations.add(conv, proposal["node"], float(cfp["demand_cores"]), sender,
                                 cfp.get("component"), cnp.ttl_s, now)
        proposal["reserved_until"] = r["expires"]
        proposal["component"] = cfp.get("component")
        cnp.log("cnp_reserve", conv=conv, state="proposed", node=r["node"], cores=r["cores"],
                holder=sender, component=r["component"], ttl_s=cnp.ttl_s)
        await cnp.send(self, sender, "propose", conv, proposal, "participant")


class InitiatorBehaviour(CyclicBehaviour):
    """PROPOSE/REFUSE (and FAILURE after an accept) from participants.

    Replies of an open negotiation go to its queue; a PROPOSE that arrives
    after the deadline is rejected at once so the participant frees it.
    """

    def __init__(self, cnp):
        super().__init__()
        self.cnp = cnp

    async def run(self):
        msg = await self.receive(timeout=5)
        if not msg:
            return
        cnp = self.cnp
        try:
            performative, conv, sender, body = cnp.received(msg)
        except ValueError as e:
            print(f"[CNP] ⚠️  Bad message: {e!r}")
            return
        if conv in cnp.inbox:
            await cnp.inbox[conv].put((performative, sender, body))
        elif performative == "propose":
            await cnp.send(self, sender, "reject-proposal", conv,
                           {"node": body.get("node"), "component": body.get("component"),
                            "reason": "late"}, "initiator")
        elif performative == "failure":
            # The host could not honour an accept (its reservation had expired).
            contract = cnp.contracts.pop(conv, None)
            cnp.log("cnp_contract_broken", conv=conv, participant=sender, contract=contract,
                    reason=body.get("reason"))


class SweepBehaviour(PeriodicBehaviour):
    """Releases reservations whose TTL is over (proposed or accepted)."""

    def __init__(self, cnp, period):
        super().__init__(period=period)
        self.cnp = cnp

    async def run(self):
        for conv, item in self.cnp.reservations.expire(time.time()):
            self.cnp.release_logged(conv, item, "expired")
