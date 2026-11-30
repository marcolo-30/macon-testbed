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
# Params: those of qos_threshold. The CFP state size is the component's
#   "state_mib" in the app conf (optional).
import importlib.util
import os

import cnp

_spec = importlib.util.spec_from_file_location(
    "macon_policy_qos_threshold_base", os.path.join(os.path.dirname(__file__), "qos_threshold.py"))
_base = importlib.util.module_from_spec(_spec)
_base.Policy = Policy
_spec.loader.exec_module(_base)


class CustomPolicy(_base.CustomPolicy):

    def __init__(self, agent):
        super().__init__(agent)
        self.request = None       # CFP request for the next negotiation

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
        demand = max(0.1, self.cpu(here) * growth)
        weights = self.weights()

        def score(node, free):
            mean_rtt = sum(self.rtt(node, p) for p in peers) / len(peers) if peers else 0.0
            tier = self.agent.nodes.get(node, {}).get("tier")
            return cnp.score(min(1.0, free / demand), mean_rtt, tier, weights)

        stay = score(here, self.capacity(here))             # stay: all its node's CPU
        min_score = round(stay + float(self.param("margin")), 3)
        scores = {here: stay}
        for node in self.site():
            info = self.agent.nodes.get(node, {})
            if node == here or (tiers and info.get("tier") not in tiers):
                continue
            scores[node] = score(node, self.free(node))
        best = max(scores, key=scores.get)
        if best != here and scores[best] >= min_score:
            return best, scores

        if self.agent.cnp and self.agent.cnp.peers:          # nothing fits in my site
            self.request = {"component": comp, "demand_cores": round(demand, 3),
                            "state_mib": spec.get("state_mib"), "tiers": tiers,
                            "origin": here, "peer_nodes": peers,
                            "weights": weights, "min_score": min_score}
            scores[cnp.REMOTE] = f"CFP to peers, demand {demand:.2f} cores, min score {min_score}"
            return cnp.REMOTE, scores
        return None, scores

    # --- agent hooks -----------------------------------------------------------
    def cnp_request(self, component):
        return self.request

    def can_offer(self, node):
        if self.below > 0 or self.agent.migration_in_flight:
            return False
        placement = self.agent.placement
        return not any(self.home.get(c) == node and placement.get(c) != node
                       for c in self.migrable())
