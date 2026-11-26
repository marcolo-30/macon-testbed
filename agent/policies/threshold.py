# threshold.py - reactive policy, adapted from the original MACON threshold policy.
#
# Migrate when the application's p95 latency on its current node stays above
# p95_ms_max for `sustain` consecutive Analyze cycles. The target is fixed
# (generalized target selection comes later). No return yet: once the app
# leaves, the origin's CPU drops at once and a CPU-based return would oscillate.
#
# Params (policy.conf "params", all optional):
#   p95_ms_max  float  p95 threshold in ms                  (default 300)
#   sustain     int    consecutive cycles above threshold   (default 3)
#   target      str    logical node to migrate to           (default "fog-1")
#
# Metrics used (metrics.conf): app_p95_ms -> {continuum_node: ms}
#
# `Policy` is injected by the agent; no import needed.


class CustomPolicy(Policy):
    DEFAULTS = {"p95_ms_max": 300.0, "sustain": 3, "target": "fog-1"}

    def __init__(self, agent):
        super().__init__(agent)
        self.above = 0          # consecutive cycles above the threshold
        self.last_p95 = None

    def param(self, name):
        return self.params.get(name, self.DEFAULTS[name])

    def should_migrate(self):
        node = self.agent.current_node
        target = self.param("target")
        if node == target:
            self.above = 0
            return False

        p95 = (self.agent.knowledge.get("app_p95_ms") or {}).get(node)
        self.last_p95 = p95
        limit = float(self.param("p95_ms_max"))
        sustain = int(self.param("sustain"))

        if p95 is None or p95 <= limit:
            if self.above:
                print(f"[Analyze] threshold: p95={p95} back under {limit} ms, counter reset")
            self.above = 0
            return False

        self.above += 1
        print(f"[Analyze] threshold: p95={p95:.0f} ms > {limit:.0f} ms on {node} "
              f"({self.above}/{sustain})")
        if self.above >= sustain:
            self.above = 0
            return True
        return False

    def select_target_node(self):
        return self.param("target")

    def get_reason(self, target_node):
        return (f"p95 {self.last_p95:.0f} ms > {float(self.param('p95_ms_max')):.0f} ms "
                f"for {int(self.param('sustain'))} cycles on {self.agent.current_node}")
