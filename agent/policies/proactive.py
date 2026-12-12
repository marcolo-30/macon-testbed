# proactive.py - migrate BEFORE the application QoS breaks, from a decision tree.
#
# get_required_metrics: those of reactive.py plus what the model reads
#   (agent/predict_features.py: arrivals per minute, offered load now, stage time).
# should_migrate: P(QoS < qos_min within the model's horizon) >= p_min while QoS is
#   still fine (one move per alarm: re-armed when P falls below rearm_p or the
#   component changes node); QoS < qos_min as a fallback; and the return home as in
#   reactive.py: by cost (P(breach at home) from the model where the demand would not
#   fit) or by rule (QoS healthy and the current load fits at home).
# select_target_node: the same as reactive.py (policy_lib.best_node), so the two
#   policies differ only in when they act; except that after an alarm the demand is at
#   least what the component can use where it is: the model predicts that this node will
#   not be enough, while the measured demand (5 min peak) still lags behind an early ramp
#   (dash-check7: it moved to edge-2, the same size as edge-1, and broke there).
# Params: see DEFAULTS; `model` (.pkl from ml/train_tree.py, or its .json) is required.
import os
import time

import policy_lib as lib
import predict_features as pf
from predict_tree import load_model


class CustomPolicy(Policy):
    DEFAULTS = {"qos_min": 0.8, "sustain": 1, "min_dwell_s": 60.0, "margin": 0.05, "local_min_fit": 0.8, "fit_margin": 1.3, "revisit_s": 300.0,
                "model": None, "p_min": 0.7, "rearm_p": 0.3,
                "return": "cost",                       # "cost" | "rule" | "never" (as reactive.py)
                "w_res": 0.05, "horizon_s": 30.0, "return_qos": 0.95, "return_sustain": 6}

    def __init__(self, agent):
        super().__init__(agent)
        self.below = self.healthy = 0
        self.going_home = False
        self.model = None
        self.history = pf.History()
        self.armed, self.watched_node = True, None

    def get_required_metrics(self):
        stage = "app_stage_duration_seconds"
        return {
            "app_qos": 'avg(app_qos{app="{app}"})',
            "demand_cores": 'max_over_time((sum(rate(app_arrivals_total{app="{app}"}[30s])) * {cpu_s})[5m:15s])',
            "own_cpu_cores": {"query": 'sum by (component) (label_replace(k8s_pod_cpu_utilization_ratio'
                                       '{k8s_namespace_name="{namespace}"}, "component", "$1", "k8s_pod_name", '
                                       '"(.+)-[a-z0-9]+-[a-z0-9]+"))',
                              "type": "per_node", "node_label": "component"},
            "arrivals_per_min": 'sum(rate(app_arrivals_total{app="{app}"}[30s])) * 60',
            "offered_now_cores": 'sum(rate(app_arrivals_total{app="{app}"}[1m])) * {cpu_s}',
            "demand_now_cores": 'sum(rate(app_arrivals_total{app="{app}"}[1m])) * {cpu_s}',
            "stage_s": {"query": f'sum by (component) (rate({stage}_sum{{app="{{app}}"}}[30s])) / '
                                 f'sum by (component) (rate({stage}_count{{app="{{app}}"}}[30s]))',
                        "type": "per_node", "node_label": "component"},
        }

    def load(self):
        if self.model is None:
            path = self.param("model")
            if not path:
                raise ValueError("proactive needs params.model (a .pkl or .json from ml/train_tree.py)")
            if not os.path.isabs(path):
                config = os.path.dirname(os.path.abspath(self.agent.policies_dir))
                path = next((os.path.join(b, path) for b in (config, os.path.dirname(config))
                             if os.path.exists(os.path.join(b, path))), path)
            self.model = load_model(path)
        return self.model

    def features(self, comp, node):
        """Model features as if comp ran on node (same load; that node's capacity)."""
        a = self.agent
        feats = pf.compute(self.history)
        if feats is None or node == a.placement.get(comp):
            return feats
        cap = lib.capacity(a, node)
        offered = feats["offered_now_cores"]
        feats = dict(feats, load_ratio=offered / cap, cpu_util=(lib.cpu(a, node) + offered) / cap)
        if feats["cpu_util"] < 0.95:
            feats["cpu_sat_s"] = 0.0
        return feats

    def breach_at(self, comp, node):
        """0 where the demand fits (capacity rules a breach out), else the model's P."""
        if lib.breach_if_moved(self.agent, comp, node) == 0.0:
            return 0.0
        feats = self.features(comp, node)
        return 1.0 if feats is None else self.load().predict_proba(feats)

    def should_migrate(self):
        a = self.agent
        qos = a.knowledge.get("app_qos")
        comp = a.choose_component()
        if qos is None or comp is None:
            return False
        here, home = a.placement.get(comp), a.home.get(comp)
        self.history.add(time.monotonic(), pf.sample_from_knowledge(a.knowledge, comp, here, lib.capacity(a, here)))
        if here != self.watched_node:                 # new placement: the old alarm no longer applies
            self.armed, self.watched_node = True, here
        qmin = float(self.param("qos_min"))
        self.below = self.below + 1 if qos < qmin else 0
        self.healthy = self.healthy + 1 if qos >= float(self.param("return_qos")) else 0
        settled = time.monotonic() - a.arrived.get(comp, float("-inf")) >= float(self.param("min_dwell_s"))
        self.going_home, self.why, self.p = False, "", None
        if not settled:
            return False
        if self.below >= int(self.param("sustain")):
            self.why = f"QoS {qos:.2f} < {qmin}"
            return True
        feats = pf.compute(self.history)
        if feats is not None:
            p, path = self.load().explain(feats)
            if not self.armed and p < float(self.param("rearm_p")):
                self.armed = True
            if self.armed and p >= float(self.param("p_min")):
                self.armed, self.p = False, p
                self.why = f"P(QoS breach within {self.model.horizon_s:g} s) = {p:.2f} [{'; '.join(path)}]"
                return True
        if here == home or lib.home_lent(a, home):
            return False
        mode = self.param("return")
        if mode == "cost":
            d = lib.go_home_by_cost(a, comp, home, self.breach_at(comp, here), self.breach_at(comp, home),
                                    horizon_s=float(self.param("horizon_s")), w_res=float(self.param("w_res")))
            if d["go"]:
                self.going_home = True
                self.why = (f"cheaper at home: stay {d['stay']:.1f} vs home {d['home']:.1f} "
                            f"(P breach {d['p_here']:.2f} / {d['p_home']:.2f}) over {d['horizon_s']:g} s")
        elif mode == "rule" and self.healthy >= int(self.param("return_sustain")):
            now = a.knowledge.get("demand_now_cores")
            cores = None if now is None else float(now) * float(self.param("fit_margin"))
            if lib.breach_if_moved(a, comp, home, cores) == 0.0:
                self.going_home = True
                self.why = f"QoS healthy for {self.healthy} checks and {home} has room"
        return self.going_home

    def select_target_node(self):
        a = self.agent
        comp = a.target_component
        if self.going_home:
            return a.home.get(comp)
        qos = a.knowledge.get("app_qos")
        need = None
        if self.p is not None:                          # a breach is expected here
            if qos is not None:                         # QoS here = 1 - P
                qos = min(qos, 1.0 - self.p)
            need = max(lib.demand(a, comp), lib.stay_free(a, comp))   # the load ahead outgrows this node
        node, scores = lib.best_node(a, comp, qos=qos, need=need,
                                     qos_min=float(self.param("qos_min")), margin=float(self.param("margin")),
                                     local_min_fit=float(self.param("local_min_fit")),
                                     fit_margin=float(self.param("fit_margin")),
                                     revisit_s=float(self.param("revisit_s")))
        self.why = f"{self.why}; scores {scores}"
        print(f"[Plan] {comp}: {scores} -> {node}")
        return node
