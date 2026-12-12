"""Synthetic QoS application.

GET /work?cpu_ms=N burns N ms of CPU *time* (not wall time), so when the node's
CPU quota is exhausted the same request takes longer: that is the QoS degradation.
Request latency is exported through OpenTelemetry (OTLP) as a histogram.

Application QoS contract (docs/scenario.md, section 2): every uvicorn worker
process exports `app_qos` (its requests of the last QOS_WINDOW_S seconds) and
`app_offered_cores` (its arrival rate x mean CPU time per request); `app` and
`domain` come from OTEL_RESOURCE_ATTRIBUTES. Aggregate the processes with
avg(app_qos) and sum(app_offered_cores).
  QOS_SPEC      JSON qos block ({"kind": "simple", "slo_ms": 300} or composite);
                default: simple with QOS_SLO_MS (default 300)
  QOS_WINDOW_S  default 30
"""
import json
import os
import socket
import time

from fastapi import FastAPI, Query, Request
from opentelemetry import metrics
from opentelemetry.metrics import Observation
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource

from qoswindow import OfferedCores, QosWindow

BUCKETS = [0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.075, 0.1, 0.15, 0.25, 0.5, 1, 2.5, 5, 10, 20]

# Endpoint, export interval and resource attributes come from the standard
# OTEL_* environment variables (OTEL_EXPORTER_OTLP_ENDPOINT, OTEL_SERVICE_NAME, ...)
provider = MeterProvider(
    resource=Resource.create({"service.instance.id": f"{socket.gethostname()}-{os.getpid()}"}),
    metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())],
    views=[
        View(
            instrument_name="app.request.duration",
            aggregation=ExplicitBucketHistogramAggregation(BUCKETS),
        )
    ],
)
metrics.set_meter_provider(provider)
meter = metrics.get_meter("qos-app")
request_duration = meter.create_histogram(
    "app.request.duration", unit="s", description="Server-side request latency (includes queueing)"
)
requests_total = meter.create_counter("app.requests", description="Requests served")

QOS_SPEC = json.loads(os.getenv("QOS_SPEC") or json.dumps(
    {"kind": "simple", "slo_ms": float(os.getenv("QOS_SLO_MS", "300"))}))
WINDOW_S = float(os.getenv("QOS_WINDOW_S", "30"))
qos = QosWindow(QOS_SPEC, WINDOW_S)
offered = OfferedCores(WINDOW_S)
qos_state = {"qos": 1.0, "terms": {}}


def _qos(_options):
    qos_state["qos"], qos_state["terms"] = qos.compute()
    return [Observation(qos_state["qos"])]


meter.create_observable_gauge("app.qos", callbacks=[_qos], description="Application QoS, 0..1")
meter.create_observable_gauge("app.qos.term", callbacks=[
    lambda o: [Observation(v, {"term": k}) for k, v in qos_state["terms"].items()]])
meter.create_observable_gauge("app.offered.cores", callbacks=[lambda o: [Observation(offered.value())]],
                              description="Arrival rate x mean CPU time per request")

app = FastAPI(title="qos-app")


def burn_cpu(cpu_ms: float) -> float:
    """Consume `cpu_ms` of this thread's CPU time; return the CPU seconds used."""
    start = time.thread_time()
    target = start + cpu_ms / 1000.0
    while time.thread_time() < target:
        pass
    return time.thread_time() - start


@app.middleware("http")
async def record_metrics(request: Request, call_next):
    if request.url.path == "/health":
        return await call_next(request)
    start = time.perf_counter()
    token = qos.arrive()
    offered.arrive()
    try:
        response = await call_next(request)
    except Exception:
        qos.finish(token, False)
        raise
    elapsed = time.perf_counter() - start
    qos.finish(token, response.status_code < 500)
    attrs = {"http.route": request.url.path, "http.status_code": response.status_code}
    request_duration.record(elapsed, attrs)
    requests_total.add(1, attrs)
    return response


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/work")
def work(cpu_ms: float = Query(20, ge=0, le=1000)):
    offered.cpu_used(burn_cpu(cpu_ms))
    return {"cpu_ms": cpu_ms, "node": os.getenv("K8S_NODE_NAME", "unknown")}
