# qos_cnp.py - qos_threshold whose "where" outside the own site goes through Contract Net.
#
# When / what / back home: exactly qos_threshold (loaded from qos_threshold.py and
#   subclassed; that file is not changed).
# Where: first the nodes of my own site (OFFER_NODES; all nodes without Contract
#   Net), with the qos_threshold score but free CPU counted after the capacity
#   reserved for other agents. If none beats staying by `margin`, a CFP goes to
#   the peers (PEERS) and the best PROPOSE that beats staying by `margin` wins
#   (agent/cnp.py). A return home ends the contract (RELEASE to the host).
# Participant: my nodes are not offered while my QoS is below qos_min, while I am
#   migrating, or while one of my components is away from that node (it must be
#   able to come back).
# CFP backoff: after k consecutive negotiations without award for a component,
#   the next CFP waits cfp_backoff_s x cfp_backoff_factor^(k-1), capped at
#   cfp_backoff_max_s (30, 30, 60, 120, 240, 300 s with the defaults; with no
#   failure it is still the minimum time between two CFPs). Reset by an award,
#   by the app QoS back at or above qos_min, or by a peer announcing freed
#   capacity (INFORM capacity_freed). No CFP at all when every peer is known
#   (from its replies) to offer only the node the component already runs on.
# Params: those of qos_threshold, plus cfp_backoff_s (30), cfp_backoff_factor (2),
#   cfp_backoff_max_s (300), demand_headroom (1.1), lend_home (True) and
#   local_min_fit (0.8: a node of my own site is a candidate only if its free CPU
#   covers 80% of the demand). Demand = offered_cores metric
#   (arrivals/s x CPU s per study, peak of the last 5 min so a pause in an on/off
#   load does not make a small node look big enough) x headroom when available. The CFP state size is the component's
#   "state_mib" in the app conf (optional).
import importlib.util
import os
import time

import cnp

_spec = importlib.util.spec_from_file_location(
    "macon_policy_qos_threshold_base", os.path.join(os.path.dirname(__file__), "qos_threshold.py"))
_base = importlib.util.module_from_spec(_spec)
_base.Policy = Policy
_spec.loader.exec_module(_base)


class CustomPolicy(_base.CustomPolicy):
    DEFAULTS = {**_base.CustomPolicy.DEFAULTS,
                "cfp_backoff_s": 30.0,      # min time between CFPs, first backoff step
                "cfp_backoff_factor": 2.0,  # x per consecutive negotiation without award
                "cfp_backoff_max_s": 300.0,  # backoff cap
                "demand_headroom": 1.1,     # offered_cores x this = demand sent in the CFP
                "lend_home": True,          # offer my home node while my component is away
                "local_min_fit": 0.8}       # a node of my site must cover 80% of the demand

    def __init__(self, agent):
        super().__init__(agent)
        self.request = None       # CFP request for the next negotiation
        self.last_cfp = float("-inf")

    # --- my site -------------------------------------------------------------
    def site(self):
        c = self.agent.cnp
        return c.offer_nodes if c and c.offer_nodes else list(self.agent.nodes)

    def free(self, node):
        c = self.agent.cnp
        if c and node in c.offer_nodes:
            return max(0.0, c.free_cores(node))
        return max(0.0, self.capacity(node) - self.cpu(node))

    def weights(self):
        return {"w_rtt": float(self.param("w_rtt")), "w_cost": float(self.param("w_cost")),
                "tier_cost": self.param("tier_cost")}

    # --- where ---------------------------------------------------------------
    def pick_node(self, comp, growth):
        spec = self.agent.components[comp]
        here = self.agent.placement.get(comp)
        tiers = spec.get("tiers")
        peers = [self.agent.placement.get(p) for p in spec.get("peers", [])]
        peers = [p for p in peers if p]
        demand = self.demand(here, growth)
        weights = self.weights()

        def score(node, free):
            mean_rtt = sum(self.rtt(node, p) for p in peers) / len(peers) if peers else 0.0
            tier = self.agent.nodes.get(node, {}).get("tier")
            return cnp.score(min(1.0, free / demand), mean_rtt, tier, weights)

        stay = score(here, self.stay_free(here))            # stay: its node minus the rest
        min_score = round(stay + float(self.param("margin")), 3)
        scores = {here: stay}
        for node in self.site():
            info = self.agent.nodes.get(node, {})
            if node == here or (tiers and info.get("tier") not in tiers):
                continue
            free = self.free(node)
            if free / demand < float(self.param("local_min_fit")):
                continue                                     # too small for the demand
            scores[node] = score(node, free)
        best = max(scores, key=scores.get)
        if best != here and scores[best] >= min_score:
            return best, scores

        c = self.agent.cnp
        if c and c.peers:                                    # nothing fits in my site
            if not c.useful_peers(here, tiers):
                scores[cnp.REMOTE] = f"no peer offers a node other than {here}"
                return None, scores
            wait = self.cfp_wait(comp)
            if wait > 0:                                     # do not flood the peers
                scores[cnp.REMOTE] = (f"CFP backoff ({c.streak.get(comp, 0)} without award), "
                                      f"next in {wait:.0f} s")
                return None, scores
            self.last_cfp = time.monotonic()
            self.request = {"component": comp, "demand_cores": round(demand, 3),
                            "state_mib": spec.get("state_mib"), "tiers": tiers,
                            "origin": here, "peer_nodes": peers,
                            "namespace": getattr(self.agent, "namespace", None),
                            "selector": spec.get("selector"),
                            "weights": weights, "min_score": min_score}
            scores[cnp.REMOTE] = f"CFP to peers, demand {demand:.2f} cores, min score {min_score}"
            return cnp.REMOTE, scores
        return None, scores

    def cfp_wait(self, comp):
        """Seconds until the next CFP for comp may go out (<= 0: now)."""
        c = self.agent.cnp
        if c.freed_at > self.last_cfp:                       # a peer freed capacity since
            c.streak[comp] = 0
            return 0.0
        backoff = cnp.backoff_s(c.streak.get(comp, 0), float(self.param("cfp_backoff_s")),
                                float(self.param("cfp_backoff_factor")),
                                float(self.param("cfp_backoff_max_s")))
        return backoff - (time.monotonic() - self.last_cfp)

    def should_migrate(self):
        c, qos = self.agent.cnp, self.k("app_qos")
        if c and c.streak and qos is not None and qos >= float(self.param("qos_min")):
            c.streak.clear()                                 # QoS recovered: backoff over
        return super().should_migrate()

    # --- agent hooks -----------------------------------------------------------
    def cnp_request(self, component):
        return self.request

    def demand(self, here, growth):
        """Cores the component needs. With offered_cores (arrival rate x CPU per
        study, from the app) that is the real offered load; otherwise the node CPU
        scaled by stage growth (qos_threshold), which overestimates when saturated."""
        offered = self.k("offered_cores")
        if offered:
            return max(0.1, float(offered) * float(self.param("demand_headroom")))
        return max(0.1, self.cpu(here) * growth)

    def stay_free(self, here):
        """Cores the component can use if it stays: the node's capacity minus what
        everything else on it uses (own_cpu_cores = the component's pod CPU)."""
        own = self.k("own_cpu_cores")
        if own is None:
            return self.capacity(here)                    # qos_threshold behaviour
        return max(0.0, self.capacity(here) - max(0.0, self.cpu(here) - float(own)))

    def home_has_room(self, comp, home, here):
        """Do not go home while another agent occupies it (lent with lend_home)."""
        c = self.agent.cnp
        if not c or home not in c.offer_nodes:
            return True
        if c.reservations.cores(home, ("accepted", "occupied")) > 0:
            print(f"[Analyze] qos_cnp: {comp} stays on {here}: {home} is lent to another agent")
            return False
        return True

    def can_offer(self, node):
        if self.agent.migration_in_flight:
            return False
        placement = self.agent.placement
        away = any(self.home.get(c) == node and placement.get(c) != node for c in self.migrable())
        if away:                           # my component left this node (e.g. to the cloud):
            return bool(self.param("lend_home"))   # lend it; it returns only when there is room
        return self.below == 0             # my component is here: keep it while my QoS is low
