"""Features for the proactive policies (v0.8), shared by training and online use.

The same code runs in two places, so the model sees the same numbers offline and
online:
  * ml/build_dataset.py replays the metrics of saved runs (the same PromQL of the
    metrics conf, evaluated every 5 s) into a History and calls compute();
  * policies/proactive_trend.py and policies/proactive_tree.py add one sample per
    MAPE cycle (from agent.knowledge) and call compute().

Pure Python (stdlib only). Times are seconds on any monotonic clock.

A sample (one MAPE cycle) is a dict with the keys of SAMPLE_KEYS; a value may be
None (metric missing). Built from the agent knowledge by sample_from_knowledge().
"""
import math
from collections import deque

SAMPLE_KEYS = ("qos", "arrivals_per_min", "offered_now_cores", "node_cpu_cores",
               "capacity_cores", "stage_s")
# "node" (str) is also kept: node-specific features (CPU) use only the samples
# taken on the node where the component is now, so a migration needs no reset.

# Feature name -> meaning (units). Order = column order of the dataset.
FEATURES = {
    "qos": "application QoS now (0..1)",
    "qos_slope_30": "least-squares slope of QoS over the last 30 s (per minute)",
    "qos_slope_60": "least-squares slope of QoS over the last 60 s (per minute)",
    "qos_min_60": "lowest QoS of the last 60 s",
    "arrivals_per_min": "arrivals per minute now (30 s rate)",
    "arrivals_slope_30": "slope of arrivals/min over the last 30 s (per minute)",
    "offered_now_cores": "offered load now: arrival rate x CPU seconds per item (cores)",
    "load_ratio": "offered_now_cores / CPU capacity of the component's node",
    "offered_slope_60": "slope of offered_now_cores over the last 60 s (cores per minute)",
    "cpu_util": "CPU used by the component's node / its capacity",
    "cpu_slope_30": "slope of cpu_util over the last 30 s (per minute)",
    "cpu_sat_s": "seconds the node CPU has been >= 95 % of capacity without a break (0 = not saturated, or only in the newest sample)",
    "stage_s": "mean stage time of the migrable component now (s, 30 s rate)",
    "stage_slope_30": "slope of stage_s over the last 30 s (s per minute)",
    "since_load_change_s": "seconds since the arrival rate last changed sharply",
}
FEATURE_NAMES = tuple(FEATURES)

KEEP_S = 300.0          # history kept
MIN_HISTORY_S = 30.0    # compute() returns None until the history spans this long
MIN_POINTS = 3          # a slope needs at least this many points
SAT_FRACTION = 0.95     # cpu_sat_s: "saturated" threshold
LOAD_STEP_S = 15.0      # since_load_change_s: compare arrivals with 15 s earlier
LOAD_STEP_ABS = 12.0    # ... a change is sharp when > 12 /min
LOAD_STEP_REL = 0.5     # ... and > 50 % of the larger value


def clean(value):
    """float, or None for missing / NaN / infinite."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def sample_from_knowledge(knowledge, component, node, capacity_cores):
    """One sample from the agent knowledge (metrics conf names: app_qos, stage_s,
    node_cpu_cores, arrivals_per_min, offered_now_cores)."""
    k = knowledge or {}
    return {
        "qos": clean(k.get("app_qos")),
        "arrivals_per_min": clean(k.get("arrivals_per_min")),
        "offered_now_cores": clean(k.get("offered_now_cores")),
        "node_cpu_cores": clean((k.get("node_cpu_cores") or {}).get(node)),
        "capacity_cores": clean(capacity_cores),
        "stage_s": clean((k.get("stage_s") or {}).get(component)),
        "node": node,
    }


def slope(points):
    """Least-squares slope (per second) of [(t, v), ...]; None if fewer than
    MIN_POINTS points or all at the same time."""
    if len(points) < MIN_POINTS:
        return None
    n = len(points)
    mt = sum(t for t, _ in points) / n
    mv = sum(v for _, v in points) / n
    den = sum((t - mt) ** 2 for t, _ in points)
    if den <= 0:
        return None
    return sum((t - mt) * (v - mv) for t, v in points) / den


class History:
    """Samples of the last KEEP_S seconds, oldest first."""

    def __init__(self, keep_s=KEEP_S):
        self.keep_s = float(keep_s)
        self.items = deque()           # (t, sample)

    def add(self, t, sample):
        t = float(t)
        if self.items and t <= self.items[-1][0]:
            raise ValueError(f"time must increase: {t} after {self.items[-1][0]}")
        item = {key: clean(sample.get(key)) for key in SAMPLE_KEYS}
        item["node"] = sample.get("node")
        self.items.append((t, item))
        while self.items and t - self.items[0][0] > self.keep_s:
            self.items.popleft()

    def reset(self):
        """Forget everything."""
        self.items.clear()

    def __len__(self):
        return len(self.items)

    def now(self):
        return self.items[-1][0] if self.items else None

    def span(self):
        return self.items[-1][0] - self.items[0][0] if self.items else 0.0

    def series(self, key, window_s=None):
        """[(t, value)] of non-missing values with t >= now - window_s."""
        if not self.items:
            return []
        start = float("-inf") if window_s is None else self.items[-1][0] - window_s
        return [(t, s[key]) for t, s in self.items if t >= start and s[key] is not None]

    def last(self, key, node=False):
        """Most recent non-missing value of key (carried forward), or None.
        node=True: only samples taken on the newest sample's node."""
        here = self.items[-1][1]["node"] if self.items else None
        for _, s in reversed(self.items):
            if node and s["node"] != here:
                break
            if s[key] is not None:
                return s[key]
        return None

    def node_items(self, window_s=None):
        """(t, sample) of the newest contiguous stretch on the current node."""
        if not self.items:
            return []
        here, now = self.items[-1][1]["node"], self.items[-1][0]
        out = []
        for t, s in reversed(self.items):
            if s["node"] != here or (window_s is not None and t < now - window_s):
                break
            out.append((t, s))
        return out[::-1]


def _per_min(points, scale=1.0):
    s = slope([(t, v * scale) for t, v in points])
    return 0.0 if s is None else s * 60.0


def _saturated_s(history):
    """Seconds since the node CPU was last below SAT_FRACTION of capacity."""
    now, start = history.now(), None
    for t, s in reversed(history.node_items()):
        cpu, cap = s["node_cpu_cores"], s["capacity_cores"]
        if cpu is None or not cap:
            continue
        if cpu < SAT_FRACTION * cap:
            break
        start = t
    return 0.0 if start is None else now - start


def _since_load_change(history):
    arrivals = history.series("arrivals_per_min")
    now = history.now()
    for i in range(len(arrivals) - 1, -1, -1):
        t, a = arrivals[i]
        before = [v for u, v in arrivals[:i] if t - u >= LOAD_STEP_S]
        if not before:
            break
        b = before[-1]
        if abs(a - b) > max(LOAD_STEP_ABS, LOAD_STEP_REL * max(a, b)):
            return now - t
    return history.span()


def compute(history, min_history_s=MIN_HISTORY_S):
    """Feature dict (all FEATURE_NAMES, floats) at the newest sample, or None when
    the QoS now is missing or the history is shorter than min_history_s.
    Missing inputs: carried forward from the history, else 0."""
    if not history.items or history.span() < min_history_s:
        return None
    latest = history.items[-1][1]
    qos = latest["qos"]
    if qos is None:
        return None
    cap = history.last("capacity_cores", node=True) or 0.0
    cpu = history.last("node_cpu_cores", node=True)
    offered = history.last("offered_now_cores") or 0.0
    q60 = history.series("qos", 60)
    cpu_util_points = [(t, s["node_cpu_cores"] / s["capacity_cores"])
                       for t, s in history.node_items(30)
                       if s["node_cpu_cores"] is not None and s["capacity_cores"]]
    feats = {
        "qos": qos,
        "qos_slope_30": _per_min(history.series("qos", 30)),
        "qos_slope_60": _per_min(q60),
        "qos_min_60": min(v for _, v in q60),
        "arrivals_per_min": history.last("arrivals_per_min") or 0.0,
        "arrivals_slope_30": _per_min(history.series("arrivals_per_min", 30)),
        "offered_now_cores": offered,
        "load_ratio": offered / cap if cap else 0.0,
        "offered_slope_60": _per_min(history.series("offered_now_cores", 60)),
        "cpu_util": (cpu / cap) if (cpu is not None and cap) else 0.0,
        "cpu_slope_30": _per_min(cpu_util_points),
        "cpu_sat_s": _saturated_s(history),
        "stage_s": history.last("stage_s") or 0.0,
        "stage_slope_30": _per_min(history.series("stage_s", 30)),
        "since_load_change_s": _since_load_change(history),
    }
    return {name: float(feats[name]) for name in FEATURE_NAMES}


def trend_projection(features, window_s, ahead_s):
    """QoS expected ahead_s seconds from now if it keeps its recent trend: QoS now
    plus its least-squares slope over the last window_s (30 or 60) times ahead_s."""
    return features["qos"] + features[f"qos_slope_{int(window_s)}"] / 60.0 * ahead_s


def below_cycles(history, qos_min):
    """Consecutive newest samples with QoS < qos_min (the reactive rule counts these)."""
    n = 0
    for _, s in reversed(history.items):
        if s["qos"] is None or s["qos"] >= qos_min:
            break
        n += 1
    return n
