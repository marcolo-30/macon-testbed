"""Application QoS over a sliding window (docs/scenario.md, section 2).

Shared by apps/ubench, apps/qos-app and the SDK (apps/sdk/python): the files are
identical copies (each app is its own Docker build context); macon/tests checks it.

QoS spec (the `qos` block of a scenario app):
  {"kind": "simple", "slo_ms": 300}
      fraction of requests whose end-to-end latency is within slo_ms; failed
      requests, and requests still in flight for longer than slo_ms, count as outside
  {"kind": "graded", "slo_ms": 300, "tau_ms": 1000}
      mean over the requests of a score: 1 within slo_ms, exp(-(latency - slo) / tau)
      beyond it (tau_ms default 1000: 1 s of extra delay scores 0.37); failed
      requests score 0, requests in flight count with their elapsed time. QoS then
      falls gradually as a queue builds up instead of all at once
  {"kind": "composite", "terms": [{"metric": "latency", "slo_ms": 300, "weight": 0.6},
                                  {"metric": "throughput", "weight": 0.3},
                                  {"metric": "errors", "weight": 0.1}]}
      weighted sum (weights normalised) of: latency (as above), throughput
      (completed / arrived in the window, at most 1) and errors (1 - error ratio)
Every value is in 0..1, higher is better; an idle window scores 1.
"""
import itertools
import math
import threading
import time
from collections import deque

TERMS = ("latency", "throughput", "errors")


def parse_spec(spec):
    """Return ({term: normalised weight}, slo_s or None). Raises ValueError."""
    spec = spec or {"kind": "simple", "slo_ms": 300}
    kind = spec.get("kind", "simple")
    if kind == "simple":
        terms = [{"metric": "latency", "slo_ms": spec["slo_ms"], "weight": 1.0}]
    elif kind == "graded":
        terms = [{"metric": "latency", "slo_ms": spec["slo_ms"], "weight": 1.0}]
    elif kind == "composite":
        terms = list(spec.get("terms") or [])
    else:
        raise ValueError(f"qos kind must be simple, graded or composite (got {kind!r})")
    weights, slo_s = {}, None
    for t in terms:
        m = t.get("metric")
        if m not in TERMS or m in weights:
            raise ValueError(f"bad or repeated qos term {m!r} (terms: {', '.join(TERMS)})")
        w = float(t.get("weight", 1.0))
        if w < 0:
            raise ValueError(f"qos term {m}: negative weight")
        weights[m] = w
        if m == "latency":
            slo_s = float(t["slo_ms"]) / 1000.0
            if slo_s <= 0:
                raise ValueError("qos slo_ms must be positive")
    total = sum(weights.values())
    if total <= 0:
        raise ValueError("qos: weights add up to 0")
    return {m: w / total for m, w in weights.items()}, slo_s


class QosWindow:
    """Arrivals and completions of the last `window_s` seconds -> QoS and its terms."""

    def __init__(self, spec=None, window_s=30.0):
        self.weights, self.slo_s = parse_spec(spec)
        spec = spec or {}
        self.tau_s = (float(spec.get("tau_ms", 1000)) / 1000.0) if spec.get("kind") == "graded" else None
        if self.tau_s is not None and self.tau_s <= 0:
            raise ValueError("qos tau_ms must be positive")
        self.window = float(window_s)
        self.arrivals = deque()          # t
        self.done = deque()              # (t, latency_s, ok)
        self.inflight = {}               # token -> t_start
        self.ids = itertools.count()
        self.lock = threading.Lock()

    def arrive(self, now=None):
        now = time.time() if now is None else now
        token = next(self.ids)
        with self.lock:
            self.arrivals.append(now)
            self.inflight[token] = now
        return token

    def finish(self, token, ok, now=None):
        now = time.time() if now is None else now
        with self.lock:
            start = self.inflight.pop(token, now)
            self.done.append((now, now - start, bool(ok)))
        return now - start

    def compute(self, now=None):
        """(qos, {term: value})."""
        now = time.time() if now is None else now
        edge = now - self.window
        with self.lock:
            while self.arrivals and self.arrivals[0] < edge:
                self.arrivals.popleft()
            while self.done and self.done[0][0] < edge:
                self.done.popleft()
            arrived = len(self.arrivals)
            done = list(self.done)
            starts = list(self.inflight.values())
        ok = sum(1 for _, _, k in done if k)
        failed = len(done) - ok
        terms = {}
        if "latency" in self.weights and self.tau_s is not None:        # graded
            scores = [self.score(lat) if k else 0.0 for _, lat, k in done]
            scores += [self.score(now - s) for s in starts if now - s > self.slo_s]
            terms["latency"] = sum(scores) / len(scores) if scores else 1.0
        elif "latency" in self.weights:
            within = sum(1 for _, lat, k in done if k and lat <= self.slo_s)
            overdue = sum(1 for s in starts if now - s > self.slo_s)
            n = len(done) + overdue
            terms["latency"] = within / n if n else 1.0
        if "throughput" in self.weights:
            terms["throughput"] = min(1.0, ok / arrived) if arrived else 1.0
        if "errors" in self.weights:
            terms["errors"] = 1.0 - failed / len(done) if done else 1.0
        qos = sum(self.weights[m] * terms[m] for m in self.weights)
        return max(0.0, min(1.0, qos)), terms


    def score(self, latency_s):
        """Graded score of one request: 1 within the SLO, then exponential decay."""
        if latency_s <= self.slo_s:
            return 1.0
        return math.exp(-(latency_s - self.slo_s) / self.tau_s)


class OfferedCores:
    """Offered load of one component in cores: arrival rate over the window times
    the mean CPU time per request (recent requests; `nominal_s` until there are any)."""

    def __init__(self, window_s=30.0, nominal_s=0.0, samples=200):
        self.window = float(window_s)
        self.nominal = float(nominal_s)
        self.arrivals = deque()
        self.cpu = deque(maxlen=samples)
        self.lock = threading.Lock()

    def arrive(self, now=None):
        with self.lock:
            self.arrivals.append(time.time() if now is None else now)

    def cpu_used(self, seconds):
        with self.lock:
            self.cpu.append(float(seconds))

    def value(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            while self.arrivals and self.arrivals[0] < now - self.window:
                self.arrivals.popleft()
            rate = len(self.arrivals) / self.window
            mean = sum(self.cpu) / len(self.cpu) if self.cpu else self.nominal
        return rate * mean
