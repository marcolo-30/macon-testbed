"""macon_app: the MACON application QoS contract for Python apps (apps/sdk/README.md).

Copy this file and qoswindow.py next to your code (pinned deps: requirements.txt).

    from macon_app import MaconApp
    macon = MaconApp()                       # app, component, entry, QoS from the env macon sets

    def handle(request):
        with macon.request() as req:         # one request: arrival, stage time, QoS
            do_local_work()
            with req.waiting():              # time waiting for downstream components:
                call_downstream()            #   not part of this component's stage time
            if bad:
                req.fail()                   # counts outside the SLO (an exception does too)

    @macon.track                             # the same as a decorator (sync or async)
    def work(): ...

Exported over OTLP (OTEL_EXPORTER_OTLP_ENDPOINT, set by macon to the node's OTel
agent; without it nothing is exported), Prometheus names:
  app_qos                         gauge, entry only: QoS 0..1 over the last QOS_WINDOW_S
  app_qos_term{term}              gauge, entry only: each QoS term
  app_arrivals_total              counter, entry only: requests counted when they arrive
  app_offered_cores               gauge: arrival rate x mean CPU seconds per request
  app_stage_duration_seconds      histogram: time in this component without the downstream wait
  app_e2e_duration_seconds{status}  histogram, entry only: end-to-end latency
  app_handled_total{status}       counter: requests finished (ok, error)
Resource attributes app, domain, component become labels.

Environment (set by `type: container`, macon/apps/container.py; constructor
arguments are the fallback when a variable is absent):
  MACON_APP, MACON_DOMAIN, MACON_COMPONENT, MACON_ENTRY (true/false),
  MACON_CPU_S (nominal CPU seconds per request), QOS_SPEC (JSON), QOS_WINDOW_S.
"""
import functools
import inspect
import json
import os
import socket
import time
from contextlib import contextmanager

from qoswindow import OfferedCores, QosWindow, parse_spec

BUCKETS = [0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 0.75, 1,
           1.5, 2.5, 5, 10, 20, 30]          # the same as apps/ubench
DEFAULT_QOS = {"kind": "simple", "slo_ms": 300}


def _bool(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


class _Obs:
    """Stand-in for opentelemetry.metrics.Observation when OpenTelemetry is absent."""

    def __init__(self, value, attributes=None):
        self.value, self.attributes = value, attributes or {}


class _NoopInstrument:
    def add(self, *_a, **_k):
        pass

    def record(self, *_a, **_k):
        pass


class _NoopMeter:
    def create_counter(self, *_a, **_k):
        return _NoopInstrument()

    def create_histogram(self, *_a, **_k):
        return _NoopInstrument()

    def create_observable_gauge(self, *_a, **_k):
        return _NoopInstrument()


def _observation():
    try:
        from opentelemetry.metrics import Observation
        return Observation
    except ImportError:
        return _Obs


def telemetry(resource_attrs):
    """Meter exporting OTLP (gRPC) to OTEL_EXPORTER_OTLP_ENDPOINT; a no-op meter without it."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        try:
            from opentelemetry import metrics
            return metrics.get_meter("macon_app")
        except ImportError:
            return _NoopMeter()
    from opentelemetry import metrics
    from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
    from opentelemetry.sdk.resources import Resource
    views = [View(instrument_name=n, aggregation=ExplicitBucketHistogramAggregation(BUCKETS))
             for n in ("app.stage.duration", "app.e2e.duration")]
    attrs = {"service.instance.id": f"{socket.gethostname()}-{os.getpid()}", **resource_attrs}
    provider = MeterProvider(resource=Resource.create(attrs),
                             metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())],
                             views=views)
    metrics.set_meter_provider(provider)
    return metrics.get_meter("macon_app")


class Request:
    """One request in a component (use MaconApp.request())."""

    def __init__(self, owner, measure_cpu=True):
        self.owner = owner
        self.measure_cpu = measure_cpu
        self.ok = True
        self.waited = 0.0
        self.cpu_s = None
        self.stage_s = None

    def fail(self):
        """Mark the request as failed (outside the SLO, an error for the QoS terms)."""
        self.ok = False

    def cpu(self, seconds):
        """CPU seconds this request used, when the app measures them itself."""
        self.cpu_s = float(seconds)

    @contextmanager
    def waiting(self):
        """Time spent waiting for other components: excluded from the stage time."""
        t = time.monotonic()
        try:
            yield
        finally:
            self.waited += time.monotonic() - t

    def __enter__(self):
        self.owner._arrive(self)
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self.ok = False
        self.owner._finish(self)
        return False                          # exceptions propagate


class MaconApp:
    """The contract metrics of one component of a MACON app."""

    def __init__(self, app=None, component=None, entry=None, qos=None, domain=None, cpu_s=None,
                 window_s=None, meter=None):
        env = os.environ.get
        self.app = env("MACON_APP") or app
        self.domain = env("MACON_DOMAIN") or domain
        self.component = env("MACON_COMPONENT") or component
        self.entry = _bool(env("MACON_ENTRY")) if env("MACON_ENTRY") else (True if entry is None else bool(entry))
        spec = json.loads(env("QOS_SPEC")) if env("QOS_SPEC") else (qos or DEFAULT_QOS)
        parse_spec(spec)                      # ValueError on a bad spec, before serving anything
        self.qos_spec = spec
        window = float(env("QOS_WINDOW_S") or window_s or 30)
        nominal = float(env("MACON_CPU_S") or cpu_s or 0.0)
        self.window = QosWindow(spec, window) if self.entry else None
        self.offered = OfferedCores(window, nominal)
        self.state = {"qos": 1.0, "terms": {}}
        attrs = {k: v for k, v in (("app", self.app), ("domain", self.domain),
                                   ("component", self.component)) if v}
        self.meter = meter if meter is not None else telemetry(attrs)
        self._instruments()

    # --- instruments ---------------------------------------------------------------------
    def _instruments(self):
        m, obs = self.meter, _observation()
        self.stage = m.create_histogram("app.stage.duration", unit="s",
                                        description="Time in this component per request, without the downstream wait")
        self.handled = m.create_counter("app.handled", description="Requests finished, by status")
        m.create_observable_gauge("app.offered.cores", callbacks=[lambda _o: [obs(self.offered.value())]],
                                  description="Arrival rate x mean CPU time per request")
        self.arrivals = self.e2e = None
        if self.entry:
            self.arrivals = m.create_counter("app.arrivals", description="Requests arrived at the entry")
            self.e2e = m.create_histogram("app.e2e.duration", unit="s", description="End-to-end latency")

            def qos_cb(_o):
                self.compute()
                return [obs(self.state["qos"])]
            m.create_observable_gauge("app.qos", callbacks=[qos_cb], description="Application QoS, 0..1")
            m.create_observable_gauge("app.qos.term", callbacks=[
                lambda _o: [obs(v, {"term": k}) for k, v in self.state["terms"].items()]])

    def compute(self, now=None):
        """(qos, {term: value}) now; 1.0 on a non-entry component."""
        if self.window is None:
            return 1.0, {}
        self.state["qos"], self.state["terms"] = self.window.compute(now)
        return self.state["qos"], self.state["terms"]

    # --- requests -------------------------------------------------------------------------
    def request(self, measure_cpu=True):
        """Context manager for one request. measure_cpu: the CPU time of the calling thread
        (right for sync handlers run one per thread; in async code pass False and use
        MACON_CPU_S or req.cpu())."""
        return Request(self, measure_cpu)

    def track(self, func):
        """Decorator: every call is one request (async functions: no thread CPU measure)."""
        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def wrapper_async(*a, **k):
                with self.request(measure_cpu=False):
                    return await func(*a, **k)
            return wrapper_async

        @functools.wraps(func)
        def wrapper(*a, **k):
            with self.request():
                return func(*a, **k)
        return wrapper

    def _arrive(self, req):
        req.t0 = time.time()
        req.m0 = time.monotonic()
        req.c0 = time.thread_time() if req.measure_cpu else None
        req.token = self.window.arrive(req.t0) if self.window is not None else None
        if self.arrivals is not None:
            self.arrivals.add(1)
        self.offered.arrive(req.t0)

    def _finish(self, req):
        elapsed = time.monotonic() - req.m0
        req.stage_s = max(0.0, elapsed - req.waited)
        if req.cpu_s is None and req.c0 is not None:
            req.cpu_s = max(0.0, time.thread_time() - req.c0)
        if req.cpu_s is not None:
            self.offered.cpu_used(req.cpu_s)
        status = {"status": "ok" if req.ok else "error"}
        self.stage.record(req.stage_s)
        self.handled.add(1, status)
        if self.window is not None:
            latency = self.window.finish(req.token, req.ok)
            self.e2e.record(latency, status)
