# reactive.py - migrate when the application QoS falls below a threshold.
#
# get_required_metrics: app QoS, the component's demand (arrivals at the entry x CPU
#   seconds per request, peak of the last 5 min) and the CPU its pod uses.
# should_migrate: QoS < qos_min for `sustain` checks (1: a simple threshold), or, when
#   the component is away from home, going back is cheaper (return "cost") or QoS has
#   been healthy for return_sustain checks and the CURRENT load (last minute, with
#   fit_margin) fits at home (return "rule": back in every quiet period).
# select_target_node: home when going back; otherwise the best node of my domain
#   (policy_lib.best_node), or REMOTE to ask the other agents.
# Params (policy.conf "params"): see DEFAULTS.
import time

import policy_lib as lib


class CustomPolicy(Policy):
    DEFAULTS = {"qos_min": 0.8, "sustain": 1, "min_dwell_s": 60.0, "margin": 0.05, "local_min_fit": 0.8, "fit_margin": 1.3, "revisit_s": 300.0,
                "return": "cost",                       # "cost" | "rule" | "never"
                "w_res": 0.05, "horizon_s": 30.0,       # return "cost" (agent/placement_cost.py)
                "return_qos": 0.95, "return_sustain": 6}  # return "rule"

    def __init__(self, agent):
        super().__init__(agent)
        self.below = self.healthy = 0
        self.going_home = False

    def get_required_metrics(self):
        return {
            "app_qos": 'avg(app_qos{app="{app}"})',
            "demand_cores": 'max_over_time((sum(rate(app_arrivals_total{app="{app}"}[30s])) * {cpu_s})[5m:15s])',
            "demand_now_cores": 'sum(rate(app_arrivals_total{app="{app}"}[1m])) * {cpu_s}',
            "own_cpu_cores": {"query": 'sum by (component) (label_replace(k8s_pod_cpu_utilization_ratio'
                                       '{k8s_namespace_name="{namespace}"}, "component", "$1", "k8s_pod_name", '
                                       '"(.+)-[a-z0-9]+-[a-z0-9]+"))',
                              "type": "per_node", "node_label": "component"},
        }

    # --- when ------------------------------------------------------------------
    def breach_now(self, qos):
        """True when the application needs a move now (subclasses: predict it)."""
        return self.below >= int(self.param("sustain"))

    def breach_at(self, comp, node):
        """P(QoS breach if comp ran on node), for the cost of going back."""
        return lib.breach_if_moved(self.agent, comp, node)

    def should_migrate(self):
        a = self.agent
        qos = a.knowledge.get("app_qos")
        comp = a.choose_component()
        if qos is None or comp is None:
            return False
        qmin = float(self.param("qos_min"))
        self.below = self.below + 1 if qos < qmin else 0
        self.healthy = self.healthy + 1 if qos >= float(self.param("return_qos")) else 0
        here, home = a.placement.get(comp), a.home.get(comp)
        settled = time.monotonic() - a.arrived.get(comp, float("-inf")) >= float(self.param("min_dwell_s"))
        self.going_home, self.why = False, ""
        if not settled:
            return False
        if self.breach_now(qos):
            self.why = f"QoS {qos:.2f} < {qmin}"
            return True
        if here == home or qos < qmin or lib.home_lent(a, home):
            return False
        mode = self.param("return")
        if mode == "cost":
            d = lib.go_home_by_cost(a, comp, home, self.breach_at(comp, here), self.breach_at(comp, home),
                                    horizon_s=float(self.param("horizon_s")), w_res=float(self.param("w_res")))
            if d["go"]:
                self.going_home = True
                self.why = (f"cheaper at home: stay {d['stay']:.1f} vs home {d['home']:.1f} "
                            f"(migration {d['move']:.0f} included) over {d['horizon_s']:g} s")
        elif mode == "rule" and self.healthy >= int(self.param("return_sustain")):
            now = a.knowledge.get("demand_now_cores")
            cores = None if now is None else float(now) * float(self.param("fit_margin"))
            fits = lib.breach_if_moved(a, comp, home, cores) == 0.0
            if fits:
                self.going_home = True
                self.why = f"QoS healthy for {self.healthy} checks and {home} has room"
        return self.going_home

    # --- where -----------------------------------------------------------------
    def select_target_node(self):
        a = self.agent
        comp = a.target_component
        if self.going_home:
            return a.home.get(comp)
        node, scores = lib.best_node(a, comp, qos=a.knowledge.get("app_qos"),
                                     qos_min=float(self.param("qos_min")), margin=float(self.param("margin")),
                                     local_min_fit=float(self.param("local_min_fit")),
                                     fit_margin=float(self.param("fit_margin")),
                                     revisit_s=float(self.param("revisit_s")))
        self.why = f"{self.why}; scores {scores}"
        print(f"[Plan] {comp}: {scores} -> {node}")
        return node
