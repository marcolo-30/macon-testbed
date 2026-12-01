"""Decision-tree models for the proactive policy.

load_model(path) picks the loader by extension:
  .pkl   scikit-learn tree saved by ml/train_tree.py with joblib (format
         "macon-tree-pkl/1"); needs scikit-learn in the agent (requirements-ml.txt,
         same versions as training). Loading a pickle runs code: load only models
         you trained or trust.
  .json  the same tree exported to JSON, evaluated in pure Python (format
         "macon-tree/1", below); no scikit-learn needed.
Both give the same probabilities (checked by ml/train_tree.py) and the same
explain() path.

Model file (written by ml/train_tree.py), format "macon-tree/1":

  {"format": "macon-tree/1",
   "features": ["qos", "cpu_sat_s", ...],     # names from predict_features.FEATURES
   "horizon_s": 60, "qos_min": 0.8,           # what P(breach) means
   "nodes": [{"feature": "cpu_sat_s", "threshold": 7.5, "left": 1, "right": 2},
             {"leaf": true, "p": 0.04, "n": 812},
             ...]}

Node 0 is the root. A split sends a sample left when value <= threshold (the
scikit-learn convention), right otherwise. A leaf holds p = P(breach within
horizon_s) among the training rows that reached it, and n = how many.
"""
import json

FORMAT = "macon-tree/1"
PKL_FORMAT = "macon-tree-pkl/1"


class TreeModel:
    def __init__(self, model):
        if model.get("format") != FORMAT:
            raise ValueError(f"unknown model format {model.get('format')!r}, expected {FORMAT}")
        self.model = model
        self.nodes = model["nodes"]
        self.features = list(model["features"])
        self.horizon_s = model.get("horizon_s")
        self.qos_min = model.get("qos_min")
        if not self.nodes:
            raise ValueError("empty tree")
        for i, node in enumerate(self.nodes):
            if node.get("leaf"):
                p = float(node["p"])
                if not 0.0 <= p <= 1.0:
                    raise ValueError(f"node {i}: p={p} outside 0..1")
                continue
            if node["feature"] not in self.features:
                raise ValueError(f"node {i}: feature {node['feature']!r} not in the feature list")
            for side in ("left", "right"):
                child = node[side]
                if not (isinstance(child, int) and i < child < len(self.nodes)):
                    raise ValueError(f"node {i}: bad {side} child {child!r}")

    @classmethod
    def load(cls, path):
        with open(path, "r", encoding="utf-8") as f:
            return cls(json.load(f))

    def _walk(self, features):
        i, path = 0, []
        for _ in range(len(self.nodes)):
            node = self.nodes[i]
            if node.get("leaf"):
                return node, path
            name = node["feature"]
            value = features.get(name)
            if value is None:
                raise ValueError(f"feature {name!r} missing")
            go_left = float(value) <= float(node["threshold"])
            path.append(f"{name} {'<=' if go_left else '>'} {node['threshold']:g} ({float(value):.3g})")
            i = node["left"] if go_left else node["right"]
        raise ValueError("tree has a cycle")

    def predict_proba(self, features):
        """P(QoS < qos_min within horizon_s) for a feature dict."""
        return float(self._walk(features)[0]["p"])

    def explain(self, features):
        """(probability, ["feature <= threshold (value)", ...]) along the decision path."""
        leaf, path = self._walk(features)
        return float(leaf["p"]), path


class SklearnTreeModel:
    """A fitted scikit-learn DecisionTreeClassifier with the TreeModel interface."""

    def __init__(self, bundle):
        if bundle.get("format") != PKL_FORMAT:
            raise ValueError(f"unknown model format {bundle.get('format')!r}, expected {PKL_FORMAT}")
        self.bundle = bundle
        self.estimator = bundle["estimator"]
        self.features = list(bundle["features"])
        self.horizon_s = bundle.get("horizon_s")
        self.qos_min = bundle.get("qos_min")
        self.versions = bundle.get("versions", {})
        classes = list(self.estimator.classes_)
        self.pos = classes.index(1) if 1 in classes else None
        self.nodes = range(self.estimator.tree_.node_count)     # for logs: number of nodes

    @classmethod
    def load(cls, path):
        import joblib
        import sklearn
        model = cls(joblib.load(path))
        trained = model.versions.get("scikit-learn")
        if trained and trained != sklearn.__version__:
            print(f"[warn] {path}: trained with scikit-learn {trained}, running {sklearn.__version__}")
        return model

    def _row(self, features):
        missing = [n for n in self.features if features.get(n) is None]
        if missing:
            raise ValueError(f"feature {missing[0]!r} missing")
        return [[float(features[n]) for n in self.features]]

    def predict_proba(self, features):
        if self.pos is None:
            return 0.0
        return float(self.estimator.predict_proba(self._row(features))[0][self.pos])

    def explain(self, features):
        row = self._row(features)[0]
        t, i, path = self.estimator.tree_, 0, []
        while t.children_left[i] != -1:
            name, th = self.features[t.feature[i]], float(t.threshold[i])
            value = row[t.feature[i]]
            go_left = value <= th
            path.append(f"{name} {'<=' if go_left else '>'} {th:g} ({value:.3g})")
            i = t.children_left[i] if go_left else t.children_right[i]
        return self.predict_proba(features), path


def load_model(path):
    """TreeModel for .json, SklearnTreeModel for .pkl."""
    if str(path).endswith(".pkl"):
        return SklearnTreeModel.load(path)
    return TreeModel.load(path)
