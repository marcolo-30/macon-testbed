# threshold.py - reactive policy with return and hysteresis (adapted from MACON threshold).
#
# Away from home: migrate when the app's p95 on its node stays above p95_ms_max
# for `sustain` cycles. Target: "sibling" (least-loaded edge under the same fog),
# "parent" (the home node's fog) or an explicit logical node name.
# Back home: return when the app's demand would fit at home with margin, i.e.
# CPU of the node hosting the app < return_util_max * home capacity, for
# `return_sustain` cycles. The home node's own CPU is useless here: it drops as
# soon as the app leaves.
# Anti-flapping: no move until `min_dwell_s` seconds after the last one, and the
# two thresholds (p95 to leave, demand to return) are different signals.
#
# Params (policy.conf "params", all optional):
#   p95_ms_max       float  leave home above this p95 (ms)            300
#   sustain          int    consecutive cycles above p95_ms_max       3
#   target           str    "sibling" | "parent" | node name          "sibling"
#   return           bool   go back home when the load allows it      true
#   return_util_max  float  return if demand < this * home capacity   0.6
#   return_sustain   int    consecutive cycles under that demand      6
#   min_dwell_s      float  minimum time on a node before moving      60
#   capacity_cores   dict   CPU cores per profile label               {"rpi": 1, "gateway": 2, "vm": 4}
#   home             str    home node (default: where the app is at start)
#
# Metrics used (metrics.conf): app_p95_ms, node_cpu_cores ({continuum_node: value})
# `Policy` is injected by the agent; no import needed.
import time


class CustomPolicy(Policy):
    DEFAULTS = {
        "p95_ms_max": 300.0, "sustain": 3, "target": "sibling",
        "return": True, "return_util_max": 0.6, "return_sustain": 6, "min_dwell_s": 60.0,
        "capacity_cores": {"rpi": 1.0, "gateway": 2.0, "vm": 4.0}, "home": None,
    }

    def __init__(self, agent):
        super().__init__(agent)
        self.home = None
        self.node = None          # node seen in the previous cycle
        self.arrived = float("-inf")  # min_dwell_s applies after a migration, not at start
        self.above = 0            # cycles with p95 above the limit (at home)
        self.below = 0            # cycles with demand under the return limit (away)
        self.next_node = None
        self.why = ""

    def param(self, name):
        return self.params.get(name, self.DEFAULTS[name])

    def capacity(self, node):
        profile = self.agent.nodes.get(node, {}).get("profile")
        return float(self.param("capacity_cores").get(profile, 1.0))

    def cpu(self, node):
        return (self.agent.knowledge.get("node_cpu_cores") or {}).get(node)

    def choose_target(self):
        nodes, home = self.agent.nodes, self.home
        target = self.param("target")
        if target == "parent":
            return nodes.get(home, {}).get("parent")
        if target == "sibling":
            me = nodes.get(home, {})
            siblings = [n for n, info in nodes.items() if n != home
                        and info.get("tier") == me.get("tier") and info.get("parent") == me.get("parent")]
            # least-loaded sibling now
            return min(siblings, key=lambda n: self.cpu(n) or 0.0) if siblings else None
        return target

    def should_migrate(self):
        node = self.agent.current_node
        now = time.monotonic()
        if self.home is None:
            self.home = self.param("home") or node
        if node != self.node:                       # first cycle or arrived on a new node
            if self.node is not None:
                self.arrived = now
            self.node, self.above, self.below = node, 0, 0
        dwell = now - self.arrived
        min_dwell = float(self.param("min_dwell_s"))

        if node == self.home:
            p95 = (self.agent.knowledge.get("app_p95_ms") or {}).get(node)
            limit = float(self.param("p95_ms_max"))
            self.above = self.above + 1 if p95 is not None and p95 > limit else 0
            if self.above:
                print(f"[Analyze] threshold: p95={p95:.0f} ms > {limit:.0f} ms on {node} "
                      f"({self.above}/{self.param('sustain')})")
            if self.above >= int(self.param("sustain")) and dwell >= min_dwell:
                self.next_node = self.choose_target()
                self.why = (f"p95 {p95:.0f} ms > {limit:.0f} ms for {self.above} cycles on {node} "
                            f"(target rule: {self.param('target')})")
                self.above = 0
                return self.next_node is not None
            return False

        # Away from home: return when the app's demand fits at home with margin.
        if not self.param("return"):
            return False
        demand = self.cpu(node)
        limit = float(self.param("return_util_max")) * self.capacity(self.home)
        self.below = self.below + 1 if demand is not None and demand < limit else 0
        if self.below:
            print(f"[Analyze] threshold: demand {demand:.2f} cores < {limit:.2f} on {node} "
                  f"({self.below}/{self.param('return_sustain')}, dwell {dwell:.0f}s)")
        if self.below >= int(self.param("return_sustain")) and dwell >= min_dwell:
            self.next_node = self.home
            self.why = (f"demand {demand:.2f} cores < {limit:.2f} ({self.param('return_util_max')} x "
                        f"{self.home} capacity) for {self.below} cycles, dwell {dwell:.0f}s")
            self.below = 0
            return True
        return False

    def select_target_node(self):
        return self.next_node

    def get_reason(self, target_node):
        return self.why
