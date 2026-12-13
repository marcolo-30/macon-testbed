"""FIPA Contract Net between MACON agents (peer to peer, one cluster).

An initiator (a site agent whose component does not fit in its own site)
sends a CFP to its peers; each peer (participant) answers PROPOSE with one of
the nodes it is responsible for, reserving that capacity for a TTL, or REFUSE.
The initiator accepts the best proposal, rejects the others, migrates, and
then informs the host (INFORM done / FAILURE). The host keeps the capacity as
occupied until the initiator sends RELEASE (the component left that node).

Robustness (v0.7):
* Lease: while its component runs on the host's node, the holder renews the
  contract (INFORM result=renew every CNP_LEASE_S); the host frees it after
  CNP_LEASE_MISSES missed renewals (reason lease_expired) and, when it can list
  the holder's pods, after CNP_POD_ABSENT_CHECKS checks without the component
  on that node (reason component_gone). A renewal of a contract the host does
  not know (e.g. it restarted) re-creates it ("adopted").
* Stop: agent.stop() first runs ContractNet.shutdown(): RELEASE for contracts it
  holds, REJECT for proposals of open negotiations, FAILURE host_stopped for
  proposed/accepted reservations it hosts (occupied ones are kept by their
  holders' renewals and re-adopted if the host comes back).
* Capacity freed: a host that frees accepted/occupied capacity tells its peers
  and the initiators it has seen (INFORM event=capacity_freed); initiators use it
  to cut their CFP backoff. Participants add offer_nodes to their replies, so an
  initiator skips peers that can only offer the node its component runs on.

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
TO_INITIATOR = ("propose", "refuse", "failure", "inform")
_STOP = ("_stop", None, None)   # wakes an open negotiation when the agent stops

DEFAULT_CAPACITY = {"rpi": 1.0, "gateway": 2.0, "vm": 4.0}
DEFAULT_WEIGHTS = {"w_rtt": 0.2, "w_cost": 0.25,
                   "tier_cost": {"edge": 1.0, "fog": 2.0, "cloud": 4.0}}


# --- Pure logic ---------------------------------------------------------------

def receives_nothing(behaviour, message):
    """`match` for behaviours that must never take messages (the MAPE ones).

    SPADE delivers a message to every behaviour whose template matches, and a
    behaviour without template matches everything: without this, each Contract
    Net message would also pile up, unread, in the MAPE behaviours' mailboxes.
    """
    return False


class Reservations:
    """Capacity this participant promised, keyed by conversation id.

    state: proposed (TTL) -> accepted (longer TTL, migration running)
           -> occupied (lease renewed by the holder, or no TTL without lease,
           until RELEASE). Expired, rejected or lease over = removed.
    """

    def __init__(self):
        self.items = {}

    def add(self, conv, node, cores, holder, component, ttl_s, now,
            namespace=None, selector=None):
        self.items[conv] = {"node": node, "cores": cores, "holder": holder,
                            "component": component, "state": "proposed",
                            "expires": now + ttl_s, "namespace": namespace,
                            "selector": selector, "absent": 0}
        return self.items[conv]

    def accept(self, conv, ttl_s, now):
        r = self.items.get(conv)
        if not r or r["state"] != "proposed" or r["expires"] < now:
            return None
        r["state"], r["expires"] = "accepted", now + ttl_s
        return r

    def occupy(self, conv, lease_s=None, now=None):
        """accepted -> occupied; with lease_s the holder must renew before it ends."""
        r = self.items.get(conv)
        if not r or r["state"] != "accepted":
            return None
        r["state"], r["expires"] = "occupied", (now + lease_s if lease_s else None)
        return r

    def renew(self, conv, holder, lease_s, now):
        r = self.items.get(conv)
        if not r or r["holder"] != holder or r["state"] != "occupied":
            return None
        r["expires"] = now + lease_s if lease_s else None
        return r

    def adopt(self, conv, node, cores, holder, component, lease_s, now,
              namespace=None, selector=None):
        """An occupied contract this host does not know (e.g. it restarted)."""
        r = self.add(conv, node, cores, holder, component, 0, now, namespace, selector)
        r["state"], r["expires"] = "occupied", (now + lease_s if lease_s else None)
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


def backoff_s(streak, base, factor=2.0, cap=300.0):
    """Wait before the next CFP after `streak` consecutive negotiations without award.

    streak 0 or 1 -> base (also the minimum time between CFPs); 2 -> base x factor;
    ... capped at `cap` (30, 30, 60, 120, 240, 300, 300 ... with the defaults).
    """
    if streak <= 1:
        return float(base)
    return float(min(cap, base * factor ** (streak - 1)))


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
                 cpu_metric="node_cpu_cores", rtt_metric="link_rtt_ms",
                 lease_s=15.0, lease_misses=3, pod_check=True, pod_absent_checks=2):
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
        self.open = {}                       # initiator side: conv -> {sender: (performative, body)}
        self.contracts = {}                  # initiator side: conv -> {component, node, participant, state, ...}
        self.lease_s, self.lease_misses = float(lease_s), max(1, int(lease_misses))
        self.pod_check, self.pod_absent_checks = bool(pod_check), max(1, int(pod_absent_checks))
        self.peer_offers = {}                # peer -> nodes it offers (learned from its replies)
        self.initiators = set()              # agents that sent me CFPs (told when capacity frees)
        self.streak = {}                     # component -> consecutive negotiations without award
        self.freed_at = float("-inf")        # monotonic time of the last capacity_freed received
        self.stopping = False
        self.participant = None              # behaviour used to send from shutdown()
        self.pod_check_warned = set()

    @classmethod
    def from_env(cls, agent, log):
        """None unless PEERS or OFFER_NODES is set (single-agent runs stay unchanged)."""
        env = os.environ.get
        split = lambda v: [x.strip() for x in (v or "").split(",") if x.strip()]
        peers, offer = split(env("PEERS")), split(env("OFFER_NODES"))
        if not peers and not offer:
            return None
        capacity = {**DEFAULT_CAPACITY, **json.loads(env("CNP_CAPACITY_CORES") or "{}")}
        return cls(agent, log, peers=peers, offer_nodes=offer,
                   ttl_s=float(env("CNP_TTL_S", "20")),
                   accept_ttl_s=float(env("CNP_ACCEPT_TTL_S", "240")),
                   cfp_timeout_s=float(env("CNP_CFP_TIMEOUT_S", "3")),
                   margin_cores=float(env("CNP_MARGIN_CORES", "0.2")),
                   min_fit=float(env("CNP_MIN_FIT", "1.0")),
                   capacity=capacity,
                   lease_s=float(env("CNP_LEASE_S", "15")),
                   lease_misses=int(env("CNP_LEASE_MISSES", "3")),
                   pod_check=env("CNP_POD_CHECK", "1") == "1",
                   pod_absent_checks=int(env("CNP_POD_ABSENT_CHECKS", "2")))

    def start(self):
        self.participant = ParticipantBehaviour(self)
        self.agent.add_behaviour(self.participant, template("initiator", TO_PARTICIPANT))
        self.agent.add_behaviour(InitiatorBehaviour(self),
                                 template("participant", TO_INITIATOR))
        none = Template(metadata={"protocol": "macon-none"})     # periodic: receive nothing
        self.agent.add_behaviour(SweepBehaviour(self, period=1), none)
        self.agent.add_behaviour(LeaseBehaviour(self, period=self.lease_s or 15.0), none)
        # agent.stop() (SIGTERM / Ctrl+C in agent.py, or a test) first ends the
        # contracts cleanly, while the XMPP connection is still up.
        stop = self.agent.stop

        async def stop_with_shutdown():
            try:
                await self.shutdown()
            except Exception as e:
                print(f"[CNP] Shutdown error: {e!r}")
            await stop()
        self.agent.stop = stop_with_shutdown
        self.log("cnp_started", peers=self.peers, offer_nodes=self.offer_nodes,
                 ttl_s=self.ttl_s, accept_ttl_s=self.accept_ttl_s,
                 cfp_timeout_s=self.cfp_timeout_s, margin_cores=self.margin_cores,
                 min_fit=self.min_fit, lease_s=self.lease_s, lease_misses=self.lease_misses,
                 pod_check=self.pod_check, pod_absent_checks=self.pod_absent_checks)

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

    def free_cores(self, node, extra=0.0):
        """Free cores on one of my nodes, after reservations (for local decisions too).
        extra: cores of the agent's other apps there (counted like occupied capacity)."""
        r = self.reservations
        return free_cores(self.node_capacity(node), self.measured(node) or 0.0,
                          r.cores(node, ("occupied",)) + extra, r.cores(node, ("proposed", "accepted")),
                          self.margin_cores)

    def committed(self, node):
        """Cores the agent's own apps use or will use on node (agent.committed_cores;
        0 with one app or without the hook)."""
        f = getattr(self.agent, "committed_cores", None)
        return float(f(node)) if f else 0.0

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
                "occupied": r.cores(node, ("occupied",)) + self.committed(node),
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

    # --- peers ---------------------------------------------------------------------
    def learn(self, peer, body):
        """Remember the nodes a peer offers (participants send offer_nodes)."""
        offers = body.get("offer_nodes") if isinstance(body, dict) else None
        if isinstance(offers, list):
            self.peer_offers[peer] = list(offers)

    def useful_peers(self, origin, tiers=None):
        """Peers worth a CFP: offers unknown, or at least one node other than
        `origin` (where the component runs) in an allowed tier."""
        out = []
        for peer in self.peers:
            offers = self.peer_offers.get(peer)
            if offers is None:
                out.append(peer)
                continue
            for node in offers:
                tier = (self.agent.nodes.get(node) or {}).get("tier")
                if node != origin and (not tiers or tier is None or tier in tiers):
                    out.append(peer)
                    break
        return out

    def lease_for(self, body):
        """Host-side lease length: holder's renewal period x CNP_LEASE_MISSES (None = no lease)."""
        if self.lease_s <= 0:
            return None
        period = float(body.get("lease_s") or self.lease_s)
        return period * self.lease_misses

    # --- host-side release ---------------------------------------------------------
    async def freed(self, behaviour, conv, item, reason):
        """Log a removed reservation; tell peers when real capacity (accepted or
        occupied) came back, so initiators in backoff may ask again."""
        if not item:
            return
        self.release_logged(conv, item, reason)
        if item["state"] not in ("accepted", "occupied") or self.stopping:
            return
        body = {"event": "capacity_freed", "node": item["node"], "cores": item["cores"],
                "reason": reason, "offer_nodes": self.offer_nodes}
        for peer in sorted((set(self.peers) | self.initiators) - {self.me, item["holder"]}):
            await self.send(behaviour, peer, "inform", conv, body, "participant")

    async def expire(self, behaviour, now):
        for conv, item in self.reservations.expire(now):
            await self.freed(behaviour, conv, item,
                             "lease_expired" if item["state"] == "occupied" else "expired")

    def pods_on(self, namespace, selector, k8s_node):
        """Live pods of `selector` in `namespace` on that node; None if unknown
        (no Kubernetes access, e.g. RBAC limited to the agent's own namespace)."""
        try:
            from kubernetes import client
            pods = client.CoreV1Api().list_namespaced_pod(
                namespace, label_selector=selector,
                field_selector=f"spec.nodeName={k8s_node}").items
        except Exception as e:
            if namespace not in self.pod_check_warned:
                self.pod_check_warned.add(namespace)
                self.log("cnp_pod_check_unavailable", namespace=namespace,
                         error=type(e).__name__, status=getattr(e, "status", None))
            return None
        return sum(1 for p in pods if p.metadata.deletion_timestamp is None)

    async def check_pods(self, behaviour):
        """Free occupied capacity whose component is no longer on my node."""
        loop = asyncio.get_running_loop()
        for conv, r in list(self.reservations.items.items()):
            if r["state"] != "occupied" or not r.get("namespace") or not r.get("selector"):
                continue
            k8s = (self.agent.nodes.get(r["node"]) or {}).get("k8s_name")
            if not k8s:
                continue
            n = await loop.run_in_executor(None, self.pods_on, r["namespace"], r["selector"], k8s)
            if n is None or self.reservations.items.get(conv) is not r:
                continue
            r["absent"] = 0 if n > 0 else r["absent"] + 1
            if r["absent"] >= self.pod_absent_checks:
                self.reservations.drop(conv)
                await self.freed(behaviour, conv, r, "component_gone")
                await self.send(behaviour, r["holder"], "failure", conv,
                                {"node": r["node"], "component": r["component"],
                                 "reason": "component_gone"}, "participant")

    # --- holder side: lease renewal ------------------------------------------------
    async def renew_leases(self, behaviour):
        """INFORM renew for each active contract while my component is on that
        node; RELEASE if Monitor saw it elsewhere twice in a row (not migrating)."""
        placement = getattr(self.agent, "placement", None) or {}
        migrating = getattr(self.agent, "migration_in_flight", False)
        for conv, c in list(self.contracts.items()):
            if c["state"] != "active":
                continue
            here = placement.get(c["component"])
            moved = here and here != c["node"] and not migrating
            c["moved"] = c.get("moved", 0) + 1 if moved else 0
            if c["moved"] >= 2:
                del self.contracts[conv]
                await self.send(behaviour, c["participant"], "release", conv,
                                {"node": c["node"], "component": c["component"],
                                 "reason": "component_moved"}, "initiator")
                continue
            await self.send(behaviour, c["participant"], "inform", conv,
                            {"result": "renew", **self.contract_body(c)}, "initiator")

    def contract_body(self, c):
        return {"node": c["node"], "component": c["component"], "cores": c.get("cores"),
                "lease_s": self.lease_s, "namespace": c.get("namespace"),
                "selector": c.get("selector")}

    # --- stop ----------------------------------------------------------------------
    async def shutdown(self):
        """Called by agent.stop() before disconnecting (see start()).

        Holder: RELEASE every contract it holds (its component may keep running
        there; the host still counts it through the measured CPU). Initiator:
        REJECT the proposals of open negotiations, which then end without award.
        Host: FAILURE host_stopped for proposed/accepted reservations; occupied
        ones are not touched (their holders keep renewing and a restarted host
        re-adopts them; if it never comes back nothing is lost).
        """
        if self.stopping or self.participant is None:
            return
        self.stopping = True
        beh = self.participant
        released, rejected, failed = [], [], []
        for conv, replies in list(self.open.items()):
            queue = self.inbox.get(conv)
            while queue is not None and not queue.empty():
                performative, sender, body = queue.get_nowait()
                if performative != "_stop":
                    replies[sender] = (performative, body)
            for sender, (performative, body) in list(replies.items()):
                if performative == "propose":
                    await self.send(beh, sender, "reject-proposal", conv,
                                    {"node": body.get("node"), "component": body.get("component"),
                                     "reason": "initiator_stopped"}, "initiator")
                    rejected.append(conv)
            if queue is not None:
                queue.put_nowait(_STOP)
        for conv, c in list(self.contracts.items()):
            del self.contracts[conv]
            await self.send(beh, c["participant"], "release", conv,
                            {"node": c["node"], "component": c["component"],
                             "reason": "holder_stopped"}, "initiator")
            released.append(conv)
        for conv, r in list(self.reservations.items.items()):
            if r["state"] in ("proposed", "accepted"):
                self.reservations.drop(conv)
                self.release_logged(conv, r, "host_stopped")
                await self.send(beh, r["holder"], "failure", conv,
                                {"node": r["node"], "component": r["component"],
                                 "reason": "host_stopped"}, "participant")
                failed.append(conv)
        kept = [{"conv": c, "node": r["node"], "holder": r["holder"]}
                for c, r in self.reservations.items.items()]
        self.log("cnp_shutdown", released=released, rejected=rejected, failed=failed,
                 kept_occupied=kept)
        if released or rejected or failed:
            await asyncio.sleep(0.5)          # let the XMPP stream flush before disconnecting

    # --- initiator ---------------------------------------------------------------
    async def negotiate(self, behaviour, request):
        """Run one Contract Net round. Returns the awarded node or None.

        request: {component, demand_cores, state_mib, tiers, origin, peer_nodes,
                  weights, min_score}. Called from a behaviour (Plan); the
        replies arrive through InitiatorBehaviour, so receiving is not blocked.
        """
        component = request["component"]
        peers = self.useful_peers(request.get("origin"), request.get("tiers"))
        if not peers or self.stopping:
            if not self.stopping:      # no_peers: an -isolated arm (help needed, none to ask)
                self.log("cnp_cfp_skipped", component=component, origin=request.get("origin"),
                         reason="no_useful_peers" if self.peers else "no_peers",
                         peer_offers=self.peer_offers)
            return None
        conv = f"{self.agent.name}-{component}-{uuid.uuid4().hex[:8]}"
        started = time.monotonic()
        deadline = time.time() + self.cfp_timeout_s
        queue = self.inbox[conv] = asyncio.Queue()
        cfp = {k: request.get(k) for k in
               ("component", "demand_cores", "state_mib", "tiers", "origin", "peer_nodes",
                "namespace", "selector")}
        cfp["deadline"] = deadline
        self.log("cnp_cfp_start", conv=conv, component=component, peers=peers, cfp=cfp)
        replies = self.open[conv] = {}
        try:
            for peer in peers:
                await self.send(behaviour, peer, "cfp", conv, cfp, "initiator")
            while len(replies) < len(peers):
                left = deadline - time.time()
                if left <= 0:
                    break
                try:
                    performative, sender, body = await asyncio.wait_for(queue.get(), left)
                except asyncio.TimeoutError:
                    break
                if performative == "_stop":
                    break
                replies[sender] = (performative, body)
        finally:
            del self.inbox[conv]
            del self.open[conv]
        if self.stopping:                    # shutdown() already rejected the proposals
            self.log("cnp_no_award", conv=conv, component=component, reason="stopping",
                     proposals=0, refusals=0, missing=[], scores={},
                     negotiation_s=round(time.monotonic() - started, 3),
                     min_score=request.get("min_score"))
            return None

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
                       missing=[p for p in peers if p not in replies],
                       negotiation_s=round(time.monotonic() - started, 3),
                       min_score=request.get("min_score"))
        if not best:
            self.streak[component] = self.streak.get(component, 0) + 1
            self.log("cnp_no_award", streak=self.streak[component], **summary)
            return None
        self.streak[component] = 0
        node = proposals[best]["node"]
        self.contracts[conv] = {"component": component, "node": node,
                                "participant": best, "state": "accepted",
                                "cores": request.get("demand_cores"),
                                "namespace": request.get("namespace"),
                                "selector": request.get("selector")}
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
                                    {"result": "done", **self.contract_body(c)}, "initiator")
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
        await cnp.expire(self, now)
        res = cnp.reservations.items.get(conv)
        mine = res is not None and res["holder"] == sender

        if performative == "cfp":
            cnp.initiators.add(sender)
            await self.on_cfp(conv, sender, body, now)
        elif performative == "accept-proposal":
            if mine and not cnp.stopping and cnp.reservations.accept(conv, cnp.accept_ttl_s, now):
                cnp.log("cnp_reserve", conv=conv, state="accepted", node=res["node"],
                        cores=res["cores"], holder=sender, component=res["component"])
            else:
                await cnp.send(self, sender, "failure", conv,
                               {"reason": "reservation_expired", **body}, "participant")
        elif performative == "inform" and body.get("result") in ("done", "renew"):
            await self.on_inform(conv, sender, body, now, res if mine else None)
        elif performative in ("reject-proposal", "failure", "release") and mine:
            reason = {"reject-proposal": "rejected", "failure": "failure",
                      "release": "released"}[performative]
            if performative == "release" and body.get("reason") in ("holder_stopped",
                                                                     "component_moved"):
                reason = body["reason"]
            await cnp.freed(self, conv, cnp.reservations.drop(conv), reason)

    async def on_inform(self, conv, sender, body, now, res):
        """INFORM done (migration finished) or renew (lease keep-alive)."""
        cnp = self.cnp
        lease = cnp.lease_for(body)
        if res is not None and res["state"] == "accepted":
            if cnp.reservations.occupy(conv, lease, now):
                cnp.log("cnp_occupied", conv=conv, node=res["node"], cores=res["cores"],
                        holder=sender, component=res["component"], lease_s=lease)
            return
        if res is not None and cnp.reservations.renew(conv, sender, lease, now):
            return
        node = body.get("node")
        if res is None and node in cnp.offer_nodes and conv not in cnp.reservations.items \
                and not cnp.stopping:
            r = cnp.reservations.adopt(conv, node, float(body.get("cores") or 0.0), sender,
                                       body.get("component"), lease, now,
                                       body.get("namespace"), body.get("selector"))
            cnp.log("cnp_occupied", conv=conv, node=node, cores=r["cores"], holder=sender,
                    component=r["component"], lease_s=lease, adopted=True)
            return
        await cnp.send(self, sender, "failure", conv,
                       {"node": node, "component": body.get("component"),
                        "reason": "unknown_contract"}, "participant")

    async def on_cfp(self, conv, sender, cfp, now):
        cnp = self.cnp
        if cnp.stopping:
            proposal, reason = None, "host_stopping"
        elif cfp.get("deadline") and cfp["deadline"] < now:
            proposal, reason = None, "deadline_passed"
        else:
            can_offer = (getattr(getattr(cnp.agent, "policy", None), "can_offer", None)    # older policies
                         or getattr(cnp.agent, "can_offer", None))
            candidates = cnp.candidates(cfp)
            kept = [c for c in candidates if can_offer and not can_offer(c["node"])]
            candidates = [c for c in candidates if c not in kept]
            proposal, reason = build_proposal(cfp, candidates, cnp.min_fit)
            if not proposal and kept and reason == "no_offer_nodes":
                reason = "kept_for_own_app"
        if not proposal:
            await cnp.send(self, sender, "refuse", conv,
                           {"reason": reason, "component": cfp.get("component"),
                            "offer_nodes": cnp.offer_nodes}, "participant")
            return
        r = cnp.reservations.add(conv, proposal["node"], float(cfp["demand_cores"]), sender,
                                 cfp.get("component"), cnp.ttl_s, now,
                                 cfp.get("namespace"), cfp.get("selector"))
        proposal["reserved_until"] = r["expires"]
        proposal["component"] = cfp.get("component")
        proposal["offer_nodes"] = cnp.offer_nodes
        cnp.log("cnp_reserve", conv=conv, state="proposed", node=r["node"], cores=r["cores"],
                holder=sender, component=r["component"], ttl_s=cnp.ttl_s)
        await cnp.send(self, sender, "propose", conv, proposal, "participant")


class InitiatorBehaviour(CyclicBehaviour):
    """PROPOSE/REFUSE, FAILURE (after an accept, or about a contract) and
    INFORM capacity_freed from participants.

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
        cnp.learn(sender, body)
        if performative == "inform":
            if body.get("event") == "capacity_freed":
                cnp.freed_at = time.monotonic()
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
    """Releases reservations whose TTL (proposed, accepted) or lease (occupied) is over."""

    def __init__(self, cnp, period):
        super().__init__(period=period)
        self.cnp = cnp

    async def run(self):
        await self.cnp.expire(self, time.time())


class LeaseBehaviour(PeriodicBehaviour):
    """Every CNP_LEASE_S: renew the contracts I hold; check that the components
    I host are still on my nodes (Kubernetes, when allowed)."""

    def __init__(self, cnp, period):
        super().__init__(period=period)
        self.cnp = cnp

    async def run(self):
        cnp = self.cnp
        if cnp.stopping:
            return
        if cnp.lease_s > 0:
            await cnp.renew_leases(self)
        if cnp.pod_check:
            await cnp.check_pods(self)
