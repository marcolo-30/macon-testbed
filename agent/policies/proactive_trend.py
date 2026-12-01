# proactive_trend.py - qos_cnp that acts BEFORE the QoS breaks, from the QoS trend (no ML).
#
# When:  every cycle the agent's metrics go into a predict_features.History (the
#        same code that built the training dataset). While QoS >= qos_min, the
#        QoS is extrapolated: projection = QoS now + (least-squares slope over the
#        last window_s) x ahead_s. The policy acts when the projection is below
#        qos_min for `confirm` cycles in a row and the window holds >= min_points
#        samples. After acting it is disarmed until the projection is back above
#        qos_min + rearm_margin (hysteresis: one trend, one action).
#        Fallback: the reactive rule of qos_threshold (QoS < qos_min for `sustain`
#        cycles) still applies when reactive_fallback is true.
# What / where: exactly qos_cnp (and so qos_threshold without Contract Net peers).
# Back home: by cost (return_mode "cost", qos_threshold): the component returns
#        only when the expected cost at home, migration included, is lower than
#        staying; otherwise a proactive move is undone just before the burst it
#        anticipated. Subclasses (proactive_tree) override predict() and
#        breach_prob().
#        Defaults cost_horizon_s 60 (about the predictor's horizon: a longer one
#        brings the component home right before the next burst) and w_res 0.05
#        (ml/simulate_placement.py; above ~0.2 the cloud costs more than the
#        violations it avoids and not migrating is cheapest).
# Re-arming: after acting, the predictor is disarmed until its alarm clears
#        (one alarm, one move), and re-armed whenever the watched component
#        changes node (the old alarm was about the old placement).
# Params: those of qos_cnp, plus window_s (30), ahead_s (60), confirm (1),
#        min_points (5), rearm_margin (0.05), reactive_fallback (true), component
#        (the migrable component whose node is watched; default: the first one).
# Metrics: those of qos_cnp plus arrivals_per_min and offered_now_cores
#        (agent/metrics-onco-proactive.conf); missing ones only weaken the features.
import importlib.util
import os
import time

import predict_features as pf

_spec = importlib.util.spec_from_file_location(
    "macon_policy_qos_cnp_base", os.path.join(os.path.dirname(__file__), "qos_cnp.py"))
_base = importlib.util.module_from_spec(_spec)
_base.Policy = Policy
_spec.loader.exec_module(_base)


class CustomPolicy(_base.CustomPolicy):
    DEFAULTS = {**_base.CustomPolicy.DEFAULTS,
                "window_s": 30, "ahead_s": 60, "confirm": 1, "min_points": 5,
                "rearm_margin": 0.05, "reactive_fallback": True, "component": None,
                "return_mode": "cost", "cost_horizon_s": 60.0, "w_res": 0.05}
    KIND = "trend"

    def __init__(self, agent):
        super().__init__(agent)
        self.history = pf.History()
        self.streak = 0           # consecutive cycles the predictor fired
        self.armed = True
        self.last_prediction = None
        self.watched_node = None

    def watched(self):
        comp = self.param("component")
        if comp:
            return comp
        return next(iter(self.migrable()), self.agent.primary)

    def observe(self):
        comp = self.watched()
        node = self.agent.placement.get(comp)
        if self.watched_node is not None and node != self.watched_node:
            self.armed, self.streak = True, 0     # new placement: the old alarm no longer applies
        self.watched_node = node
        sample = pf.sample_from_knowledge(self.agent.knowledge, comp, node, self.capacity(node))
        self.history.add(time.monotonic(), sample)

    # --- prediction (subclasses override) ------------------------------------
    def predict(self, feats):
        """(fire, clear, text): fire = breach expected; clear = re-arm allowed."""
        w, ahead = float(self.param("window_s")), float(self.param("ahead_s"))
        n = len(self.history.series("qos", w))
        proj = pf.trend_projection(feats, w, ahead)
        qmin = float(self.param("qos_min"))
        fire = n >= int(self.param("min_points")) and proj < qmin
        clear = proj >= qmin + float(self.param("rearm_margin"))
        text = (f"QoS {feats['qos']:.2f} trending {feats[f'qos_slope_{int(w)}']:+.2f}/min "
                f"(last {w:g} s, {n} points) -> {proj:.2f} in {ahead:g} s")
        return fire, clear, text

    # --- when ----------------------------------------------------------------
    def trigger(self, qos):
        self.observe()
        reactive = super().trigger(qos)
        feats = pf.compute(self.history)
        qmin = float(self.param("qos_min"))
        if feats is not None and qos >= qmin:
            try:
                fire, clear, text = self.predict(feats)
            except Exception as e:        # e.g. model file missing: only the reactive rule acts
                print(f"[Analyze] proactive_{self.KIND}: prediction failed: {e!r}")
                fire, clear, text = False, False, "no prediction"
            self.last_prediction = text
            if not self.armed and clear:
                self.armed = True
            self.streak = self.streak + 1 if fire else 0
            if fire:
                print(f"[Analyze] proactive_{self.KIND}: {text} "
                      f"({self.streak}/{self.param('confirm')}{'' if self.armed else ', disarmed'})")
            if fire and self.armed and self.streak >= int(self.param("confirm")):
                self.armed, self.streak = False, 0
                return (f"proactive ({self.KIND}): {text}",
                        f"a QoS breach is expected ({text})")
        else:
            self.streak = 0
        if reactive and self.param("reactive_fallback"):
            return reactive
        return None
