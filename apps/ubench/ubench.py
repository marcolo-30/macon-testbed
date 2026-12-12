"""ubench: microservice graph benchmark (one image, behaviour from a service graph).

Inspired by uBench (Detti et al., IEEE TPDS 2023). Every service of the graph runs
this same program; SERVICE says which one. On GET /work a service:
  1. runs its internal job(s): cpu (N ms of CPU time), memory (touch N MiB),
     io (write and read back N KiB), sleep (N ms);
  2. calls its downstream services (`calls`), in sequence or in parallel;
  3. answers with `response_kib` KiB (502 if a job or a downstream call failed).
The entry service measures the end-to-end latency of every request and exports
the application QoS (`app_qos`, contract in docs/scenario.md section 2).
Every service exports its offered load in cores (`app_offered_cores`) and its own
time per request without the downstream wait (`ubench_stage_duration_seconds`).

Graph format: apps/ubench/README.md. Environment:
  SERVICE       name of this service in the graph (required)
  GRAPH_FILE    service graph (default /config/graph.yaml); its `qos` block is the QoS spec
  PORT          default 8080
  QOS_WINDOW_S  QoS and offered-load window (default 30)
  OTEL_*        standard OpenTelemetry variables (endpoint, resource attributes)
"""
import asyncio
import os
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.request

JOB_TYPES = ("cpu", "memory", "io", "sleep")
BUCKETS = [0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 0.75, 1,
           1.5, 2.5, 5, 10, 20, 30]


# --- internal jobs (run in worker processes; no side effects at import) ---------------
def run_job(job):
    """Run one non-sleep job; return the CPU seconds it used."""
    start = time.process_time()
    kind = job["type"]
    if kind == "cpu":
        target = start + float(job["ms"]) / 1000.0
        pi, k = 0.0, 0
        while time.process_time() < target:          # Leibniz series in small batches
            for _ in range(2000):
                pi += (4.0 if k % 2 == 0 else -4.0) / (2 * k + 1)
                k += 1
    elif kind == "memory":
        size = int(float(job["mib"]) * 2**20)
        buf = bytearray(size)
        for i in range(0, size, 4096):               # touch every page
            buf[i] = 1
        del buf
    elif kind == "io":
        data = b"u" * int(float(job["kib"]) * 1024)
        with tempfile.TemporaryFile(dir=os.environ.get("IO_DIR", "/tmp")) as f:
            f.write(data)
            f.flush()
            if job.get("sync"):
                os.fsync(f.fileno())
            f.seek(0)
            f.read()
    else:
        raise ValueError(f"unknown job type {kind!r}")
    return time.process_time() - start


def jobs_of(spec):
    jobs = spec.get("job") or []
    return [jobs] if isinstance(jobs, dict) else list(jobs)


def load_graph(path):
    import yaml
    with open(path, encoding="utf-8") as f:
        graph = yaml.safe_load(f)
    services = graph.get("services") or {}
    if not services:
        sys.exit(f"{path}: no services")
    defaults = graph.get("defaults") or {}
    for name, spec in services.items():
        spec = services[name] = {**defaults, **(spec or {})}
        for job in jobs_of(spec):
            if job.get("type") not in JOB_TYPES:
                sys.exit(f"{path}: service {name}: job type must be one of {JOB_TYPES}")
        for callee in spec.get("calls") or []:
            if callee not in services:
                sys.exit(f"{path}: service {name} calls unknown service {callee!r}")
        if spec.get("mode", "sequential") not in ("sequential", "parallel"):
            sys.exit(f"{path}: service {name}: mode must be sequential or parallel")
    graph.setdefault("entry", next(iter(services)))
    return graph


# --- service ---------------------------------------------------------------------------
def build_app():
    from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
    import multiprocessing
    from contextlib import asynccontextmanager

    from fastapi import FastAPI
    from fastapi.responses import JSONResponse, Response

    from qoswindow import OfferedCores, QosWindow

    env = os.environ.get
    service = env("SERVICE", "")
    graph = load_graph(env("GRAPH_FILE", "/config/graph.yaml"))
    if service not in graph["services"]:
        sys.exit(f"SERVICE must be one of {sorted(graph['services'])} (got {service!r})")
    spec = graph["services"][service]
    jobs = jobs_of(spec)
    calls = list(spec.get("calls") or [])
    parallel = spec.get("mode", "sequential") == "parallel"
    timeout = float(spec.get("timeout_s", 30))
    body = b"u" * int(float(spec.get("response_kib", 0)) * 1024)
    url_tpl = env("SERVICE_URL_TEMPLATE", "http://{name}:8080/work")
    is_entry = service == graph["entry"]
    window = float(env("QOS_WINDOW_S", "30"))
    nominal_cpu = sum(float(j["ms"]) / 1000 for j in jobs if j["type"] == "cpu")
    qos = QosWindow(graph.get("qos"), window) if is_entry else None
    offered = OfferedCores(window, nominal_cpu)
    state = {"ready": False, "blob": None, "qos": 1.0, "terms": {}}
    node = env("K8S_NODE_NAME", socket.gethostname())

    meter = telemetry(service)
    from opentelemetry.metrics import Observation
    stage = meter.create_histogram("ubench.stage.duration", unit="s",
                                   description="Time in this service per request, without the downstream wait")
    e2e = meter.create_histogram("ubench.e2e.duration", unit="s", description="End-to-end latency (entry only)")
    # Contract (docs/scenario.md): the same stage time under an app-independent name
    app_stage = meter.create_histogram("app.stage.duration", unit="s",
                                       description="Time in this component per request, without the downstream wait")
    requests = meter.create_counter("ubench.requests", description="Requests served")
    # Contract (docs/scenario.md): requests that reached the app, counted at the entry when
    # they arrive (not when served), so saturation does not hide the offered load.
    arrivals = meter.create_counter("app.arrivals", description="Requests arrived at the entry") if is_entry else None
    meter.create_observable_gauge("app.offered.cores", callbacks=[lambda o: [Observation(offered.value())]],
                                  description="Arrival rate x mean CPU time per request")
    meter.create_observable_gauge("ubench.state.bytes", callbacks=[
        lambda o: [Observation(len(state["blob"]) if state["blob"] else 0)]])
    if is_entry:
        def qos_cb(_):
            state["qos"], state["terms"] = qos.compute()
            return [Observation(state["qos"])]
        meter.create_observable_gauge("app.qos", callbacks=[qos_cb], description="Application QoS, 0..1")
        meter.create_observable_gauge("app.qos.term", callbacks=[
            lambda o: [Observation(v, {"term": k}) for k, v in state["terms"].items()]])

    def fetch(name):
        try:
            with urllib.request.urlopen(url_tpl.format(name=name), timeout=timeout) as r:
                r.read()
                return r.status == 200
        except (urllib.error.URLError, OSError, ValueError):
            return False

    @asynccontextmanager
    async def lifespan(_app):
        workers = int(env("WORKERS") or spec.get("workers", 4))
        pool = ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("forkserver"))
        loop = asyncio.get_running_loop()
        await asyncio.gather(*[loop.run_in_executor(pool, run_job, {"type": "cpu", "ms": 0})
                               for _ in range(workers)])                 # start the workers now
        _app.state.pool = pool
        _app.state.http = ThreadPoolExecutor(int(env("HTTP_THREADS", "64")))
        mib = float(spec.get("state_mib", 0))
        if mib > 0:                                   # in-memory state: what a migration loses
            t = time.time()
            blob = bytearray(int(mib * 2**20))
            for i in range(0, len(blob), 4096):
                blob[i] = 1
            state["blob"] = blob
            await asyncio.sleep(mib * float(spec.get("restore_ms_per_mib", 0)) / 1000)   # restore transfer
            print(f"[{service}] state {mib:g} MiB ready in {time.time() - t:.2f}s", flush=True)
        state["ready"] = True
        print(f"[{service}] ready on {node}: jobs={jobs} calls={calls} "
              f"({'parallel' if parallel else 'sequential'}) entry={is_entry} workers={workers}", flush=True)
        yield
        pool.shutdown(cancel_futures=True)

    app = FastAPI(title=f"ubench-{service}", lifespan=lifespan)

    @app.get("/health")
    def health():
        return JSONResponse({"ready": state["ready"]}, status_code=200 if state["ready"] else 503)

    @app.get("/work")
    async def work():
        loop = asyncio.get_running_loop()
        t0 = time.time()
        token = qos.arrive(t0) if is_entry else None
        if arrivals is not None:
            arrivals.add(1)
        offered.arrive(t0)
        ok, cpu, waited = True, 0.0, 0.0
        try:
            for job in jobs:
                if job["type"] == "sleep":
                    await asyncio.sleep(float(job["ms"]) / 1000)
                else:
                    cpu += await loop.run_in_executor(app.state.pool, run_job, job)
            offered.cpu_used(cpu)
            if calls:
                t = time.time()
                if parallel:
                    results = await asyncio.gather(*[loop.run_in_executor(app.state.http, fetch, c)
                                                     for c in calls])
                else:
                    results = []
                    for c in calls:
                        results.append(await loop.run_in_executor(app.state.http, fetch, c))
                        if not results[-1]:
                            break
                waited = time.time() - t
                ok = all(results)
        except Exception as e:                        # noqa: BLE001 - any failure is a failed request
            print(f"[{service}] request failed: {e!r}", flush=True)
            ok = False
        now = time.time()
        stage.record(max(0.0, now - t0 - waited))
        app_stage.record(max(0.0, now - t0 - waited))
        requests.add(1, {"status": "ok" if ok else "error"})
        if is_entry:
            e2e.record(qos.finish(token, ok, now), {"status": "ok" if ok else "error"})
        return Response(body, status_code=200 if ok else 502, media_type="application/octet-stream")

    return app


def telemetry(service):
    """OTLP metrics to the node's OTel agent (OTEL_* env vars), like qos-app.
    The resource gets component=<service>; app and domain come from OTEL_RESOURCE_ATTRIBUTES."""
    from opentelemetry import metrics
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return metrics.get_meter("ubench")           # no-op meter (local tests)
    from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
    from opentelemetry.sdk.resources import Resource
    views = [View(instrument_name=n, aggregation=ExplicitBucketHistogramAggregation(BUCKETS))
             for n in ("ubench.stage.duration", "ubench.e2e.duration", "app.stage.duration")]
    provider = MeterProvider(
        resource=Resource.create({"service.instance.id": f"{socket.gethostname()}-{os.getpid()}",
                                  "component": service}),
        metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())], views=views)
    metrics.set_meter_provider(provider)
    return metrics.get_meter("ubench")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")),
                log_level="warning", access_log=False)
