# qos_threshold.py - QoS-driven policy for multi-component apps: when, what, where.
#
# When:  the application QoS (app_qos, 0..1) stays below qos_min for `sustain` cycles.
# What:  among the migrable components, the one whose stage time grew the most
#        against its baseline (learned while QoS is healthy).
# Where: the allowed node (component "tiers") with the best score:
#          fit  - w_rtt * mean RTT to its peers / 50 ms - w_cost * tier cost / 4
#        fit = min(1, free CPU / estimated demand). The demand is the CPU of the
#        component's node scaled by its stage growth (a saturated node hides the
#        real demand). Moves only if the best score beats staying by `margin`.
# Back:  return_mode "rule" (default): a component away from home returns when
#        QoS >= return_qos for `return_sustain` cycles and the CPU of its node fits
#        in return_util_max * home capacity.
#        return_mode "cost": it returns when the expected cost over cost_horizon_s
#        is lower at home, migration included (agent/placement_cost.py):
#          cost(node) = w_res * tier_cost * cores * T + w_slo * P(breach at node) * T
#          go home if cost(home) + w_mig + w_slo * downtime_s + cost_margin < cost(here)
#        P(breach at node) = 1 if the demand does not fit in the node's free CPU
#        (subclasses predict it: proactive_tree uses its model). Units are those of
#        experiments/cost.json (seconds of SLO violation).
# Anti-flapping: min_dwell_s after a move of that component.
# Subclasses that only change *when* override trigger() (e.g. proactive_trend.py).
#
# Params (policy.conf "params", all optional): see DEFAULTS.
# Metrics (metrics conf): app_qos (scalar), stage_s {component}, node_cpu_cores {node},
#   link_rtt_ms {"node->peer"}.
# App (app conf): components with deployment, migrable, tiers, peers.
import time

import placement_cost


class CustomPolicy(Policy):
    DEFAULTS = {
        "qos_min": 0.8, "sustain": 3, "min_dwell_s": 60.0,
        "return": True, "return_qos": 0.95, "return_sustain": 6, "return_util_max": 0.6,
        "capacity_cores": {"rpi": 1.0, "gateway": 2.0, "vm": 4.0},
        "tier_cost": {"edge": 1.0, "fog": 2.0, "cloud": 4.0},
        "w_rtt": 0.2, "w_cost": 0.25, "margin": 0.05, "max_growth": 3.0,
        "return_mode": "rule", "cost_horizon_s": 120.0, "w_slo": 1.0, "w_mig": 10.0,
        "w_res": 0.01, "downtime_s": 5.0, "cost_margin": 0.0,
    }

    def __init__(self, agent):
        super().__init__(agent)
        self.home = {}            # component -> node at start
        self.node = {}            # component -> node seen last cycle
        self.arrived = {}         # component -> monotonic time of the last move
        self.baseline = {}        # component -> stage time while healthy
        self.below = 0
        self.healthy = 0
        self.next_component = self.next_node = None
        self.why = ""
        self.summary = ""         # the reason in plain words (shown in Grafana)

    def param(self, name):
        return self.params.get(name, self.DEFAULTS[name])

    # --- knowledge helpers ---------------------------------------------------
    def k(self, name):
        return self.agent.knowledge.get(name)

    def cpu(self, node):
        return (self.k("node_cpu_cores") or {}).get(node) or 0.0

    def capacity(self, node):
        profile = self.agent.nodes.get(node, {}).get("profile")
        return float(self.param("capacity_cores").get(profile, 1.0))

    def rtt(self, a, b):
        if a == b:
            return 0.0
        links = self.k("link_rtt_ms") or {}
        return links.get(f"{a}->{b}") or links.get(f"{b}->{a}") or 50.0

    def migrable(self):
        return {c: s for c, s in self.agent.components.items() if s.get("migrable")}

    # --- when ----------------------------------------------------------------
    def should_migrate(self):
        now = time.monotonic()
        placement = self.agent.placement
        for c in self.agent.components:
            where = placement.get(c)
            self.home.setdefault(c, where)
            if where != self.node.get(c):
                if self.node.get(c) is not None:
                    self.arrived[c] = now
                self.node[c] = where
        qos = self.k("app_qos")
        stages = self.k("stage_s") or {}
        if qos is None:
            return False

        if qos >= float(self.param("return_qos")):           # learn baselines while healthy
            for c, v in stages.items():
                if v is not None:
                    b = self.baseline.get(c)
                    self.baseline[c] = v if b is None else 0.8 * b + 0.2 * v
        self.below = self.below + 1 if qos < float(self.param("qos_min")) else 0
        self.healthy = self.healthy + 1 if qos >= float(self.param("return_qos")) else 0
        dwell_ok = lambda c: now - self.arrived.get(c, float("-inf")) >= float(self.param("min_dwell_s"))

        if self.below:
            print(f"[Analyze] qos_threshold: QoS {qos:.2f} < {self.param('qos_min')} "
                  f"({self.below}/{self.param('sustain')})")
        trigger = self.trigger(qos)
        if trigger:
            self.below = 0
            when_why, when_summary = trigger
            comp, growth = self.pick_component(stages)
            if comp is None:
                print("[Plan] qos_threshold: no migrable component with stage data")
                return False
            if not dwell_ok(comp):
                print(f"[Plan] qos_threshold: {comp} moved less than min_dwell_s ago")
                return False
            target, scores = self.pick_node(comp, growth)
            self.summary = f"{when_summary} and {comp} is {growth:.1f}x slower than usual"
            self.why = (f"{when_why}; "
                        f"what: {comp} (stage {stages.get(comp, 0):.1f}s, x{growth:.1f} baseline); "
                        f"where: {scores}")
            print(f"[Plan] qos_threshold: {self.why}")
            if target is None:
                return False
            self.next_component, self.next_node = comp, target
            return True

        # Back home
        if self.param("return") and self.param("return_mode") == "cost":
            if qos >= float(self.param("qos_min")):
                for c in self.migrable():
                    here, home = placement.get(c), self.home.get(c)
                    if not (here and home and here != home and dwell_ok(c)):
                        continue
                    go, d = self.return_by_cost(c, here, home)
                    if go and self.home_has_room(c, home, here):
                        self.healthy = 0
                        self.next_component, self.next_node = c, home
                        self.summary = (f"staying on {here} would cost {d['stay']:.1f} over the next "
                                        f"{d['horizon_s']:g} s, going back to {home} {d['home']:.1f} "
                                        f"(migration included): it goes back home")
                        self.why = (f"cost: stay {d['stay']:.2f} (P breach {d['p_here']:.2f}) vs home "
                                    f"{d['home']:.2f} (P breach {d['p_home']:.2f}, move {d['move']:.2f}), "
                                    f"{d['cores']:.2f} cores, T {d['horizon_s']:g} s")
                        return True
        elif self.param("return") and self.healthy >= int(self.param("return_sustain")):
            for c in self.migrable():
                here, home = placement.get(c), self.home.get(c)
                if here and home and here != home and dwell_ok(c):
                    limit = float(self.param("return_util_max")) * self.capacity(home)
                    if self.cpu(here) < limit and self.home_has_room(c, home, here):
                        self.healthy = 0
                        self.next_component, self.next_node = c, home
                        self.summary = (f"app QoS is healthy again ({qos:.2f}) and {home} "
                                        f"has room for {c}: it goes back home")
                        self.why = (f"QoS {qos:.2f} >= {self.param('return_qos')} for "
                                    f"{self.param('return_sustain')} cycles and {c} uses "
                                    f"{self.cpu(here):.2f} cores < {limit:.2f} at home ({home})")
                        return True
        return False

    def trigger(self, qos):
        """When to act (subclasses change only this): (why, summary) or None.
        Reactive: QoS below qos_min for `sustain` consecutive cycles."""
        if self.below >= int(self.param("sustain")):
            return (f"QoS {qos:.2f} < {self.param('qos_min')} for {self.param('sustain')} cycles",
                    f"app QoS {qos:.2f} stayed under {self.param('qos_min')} for "
                    f"{self.param('sustain')} checks")
        return None

    def home_has_room(self, comp, home, here):
        """Extra check before going home (subclasses: e.g. home lent to another agent)."""
        return True

    # --- cost of a placement (return_mode "cost") ----------------------------
    def component_cores(self, comp, here):
        """CPU the component uses now (own_cpu_cores metric, else its node's CPU)."""
        own = self.k("own_cpu_cores")
        return max(0.1, float(own) if own is not None else self.cpu(here))

    def demand_cores(self, comp, here):
        """CPU the component will need: the offered load when the app reports it."""
        offered = self.k("offered_cores")
        return max(0.1, float(offered)) if offered else self.component_cores(comp, here)

    def breach_prob(self, comp, node, here):
        """P(QoS breach if comp runs on node). Here: does the demand fit in the free
        CPU of node (its CPU minus the component's own when it already runs there)?"""
        used = self.cpu(node) - (self.component_cores(comp, here) if node == here else 0.0)
        free = self.capacity(node) - max(0.0, used)
        return 1.0 if self.demand_cores(comp, here) > free else 0.0

    def tier_price(self, node):
        tier = self.agent.nodes.get(node, {}).get("tier")
        return float(self.param("tier_cost").get(tier, 1.0))

    def return_by_cost(self, comp, here, home):
        # the load to run, the same on both nodes (what it uses now depends on the
        # node: a bigger node lets it take more cores)
        cores = self.demand_cores(comp, here)
        w = {k: float(self.param(k)) for k in ("w_slo", "w_mig", "w_res", "downtime_s", "cost_margin")}
        d = placement_cost.compare(
            here={"price": self.tier_price(here), "p_breach": self.breach_prob(comp, here, here)},
            home={"price": self.tier_price(home), "p_breach": self.breach_prob(comp, home, here)},
            cores=cores, horizon_s=float(self.param("cost_horizon_s")), **w)
        print(f"[Analyze] {comp} on {here}: stay {d['stay']:.2f} vs home {home} {d['home']:.2f} "
              f"-> {'go home' if d['go'] else 'stay'}")
        return d["go"], d

    # --- what ----------------------------------------------------------------
    def pick_component(self, stages):
        best, best_growth = None, 0.0
        for c in self.migrable():
            v = stages.get(c)
            if v is None:
                continue
            base = self.baseline.get(c) or v
            growth = v / base if base > 0 else 1.0
            if best is None or growth > best_growth:
                best, best_growth = c, growth
        return best, min(max(best_growth, 1.0), float(self.param("max_growth")))

    # --- where ---------------------------------------------------------------
    def pick_node(self, comp, growth):
        spec = self.agent.components[comp]
        here = self.agent.placement.get(comp)
        tiers = spec.get("tiers")
        peers = [self.agent.placement.get(p) for p in spec.get("peers", [])]
        peers = [p for p in peers if p]
        demand = max(0.1, self.cpu(here) * growth)
        cost = self.param("tier_cost")

        def score(node, free):
            fit = min(1.0, free / demand)
            mean_rtt = sum(self.rtt(node, p) for p in peers) / len(peers) if peers else 0.0
            tier = self.agent.nodes.get(node, {}).get("tier")
            return round(fit - float(self.param("w_rtt")) * mean_rtt / 50.0
                         - float(self.param("w_cost")) * float(cost.get(tier, 1.0)) / 4.0, 3)

        scores = {here: score(here, self.capacity(here))}            # stay: all its node's CPU
        for node, info in self.agent.nodes.items():
            if node == here or (tiers and info.get("tier") not in tiers):
                continue
            scores[node] = score(node, max(0.0, self.capacity(node) - self.cpu(node)))
        best = max(scores, key=scores.get)
        if best == here or scores[best] < scores[here] + float(self.param("margin")):
            return None, scores
        return best, scores

    # --- agent hooks -----------------------------------------------------------
    def select_component(self):
        return self.next_component

    def select_target_node(self):
        return self.next_node

    def get_reason(self, target_node):
        return self.why
