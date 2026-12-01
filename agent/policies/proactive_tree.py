# proactive_tree.py - proactive_trend whose prediction is a small decision tree.
#
# When:  the features of predict_features.compute() (the same code that built the
#        training set) go through the tree in `model`, trained by ml/train_tree.py:
#        a .pkl (scikit-learn, default; needs agent/requirements-ml.txt) or the
#        same tree as .json (pure Python). See agent/predict_tree.py. The policy acts
#        when P(QoS < qos_min within the model horizon) >= p_min for `confirm`
#        cycles while QoS is still >= qos_min, then is disarmed until P < rearm_p.
#        Reactive fallback as in proactive_trend.
# What / where / back home: qos_cnp (unchanged).
# Params: those of proactive_trend, plus model (path; relative paths are tried
#        against the agent config dir, then its parent, i.e. the repo root;
#        required: no default, a model belongs to one application), p_min (0.7: from ml/simulate_policy.py,
#        far fewer false moves than 0.5 for almost the same breaches caught),
#        rearm_p (0.3).
import importlib.util
import os

from predict_tree import load_model

_spec = importlib.util.spec_from_file_location(
    "macon_policy_proactive_trend_base", os.path.join(os.path.dirname(__file__), "proactive_trend.py"))
_base = importlib.util.module_from_spec(_spec)
_base.Policy = Policy
_spec.loader.exec_module(_base)


class CustomPolicy(_base.CustomPolicy):
    DEFAULTS = {**_base.CustomPolicy.DEFAULTS,
                "model": None, "p_min": 0.7, "rearm_p": 0.3}
    KIND = "tree"

    def __init__(self, agent):
        super().__init__(agent)
        self.model = None

    def model_path(self):
        path = self.param("model")
        if not path:
            raise ValueError("proactive_tree needs params.model (a .pkl or .json from ml/train_tree.py)")
        if os.path.isabs(path):
            return path
        config_dir = os.path.dirname(os.path.abspath(self.agent.policies_dir))
        for base in (config_dir, os.path.dirname(config_dir)):
            if os.path.exists(os.path.join(base, path)):
                return os.path.join(base, path)
        raise FileNotFoundError(f"model {path} not found in {config_dir} or its parent")

    def predict(self, feats):
        if self.model is None:            # params are set after __init__: load lazily
            self.model = load_model(self.model_path())
            print(f"[Analyze] proactive_tree: model {self.model_path()} "
                  f"(horizon {self.model.horizon_s} s, {len(self.model.nodes)} nodes)")
        p, path = self.model.explain(feats)
        fire = p >= float(self.param("p_min"))
        clear = p < float(self.param("rearm_p"))
        text = f"P(breach within {self.model.horizon_s:g} s) = {p:.2f} [{'; '.join(path)}]"
        return fire, clear, text
