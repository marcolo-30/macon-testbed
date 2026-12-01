"""onco-pipeline: synthetic oncology imaging pipeline over MQTT (one image, role by ROLE).

Roles (see DESIGN.md):
  scanner    emits synthetic chest CT studies (slices) following a seeded schedule
  ingest     anonymises and compresses slices
  assembler  collects slices into complete studies (state: partial studies)
  analysis   nodule analysis + follow-up against the patient's prior study
             (state: cache of priors, checkpointed to the archive on SIGTERM)
  triage     end of the pipeline: alerts, per-stage times and the app QoS
  archive    object store over HTTP (PACS stand-in): priors and checkpoints

No patient data: every image is a seeded synthetic phantom.
Message = 4-byte header length + JSON header + binary body.
"""
import http.server
import io
import json
import math
import os
import random
import signal
import socket
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from collections import deque
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

env = os.environ.get
ROLE = env("ROLE", "")
MQTT_HOST = env("MQTT_HOST", "onco-broker")
MQTT_PORT = int(env("MQTT_PORT", "1883"))
ARCHIVE_URL = env("ARCHIVE_URL", "http://onco-archive:8080")
NODE = env("K8S_NODE_NAME", socket.gethostname())

T_RAW, T_CLEAN, T_STUDIES = "onco/slices/raw", "onco/slices/clean", "onco/studies"
T_FINDINGS, T_ALERTS, T_ARRIVALS = "onco/findings", "onco/alerts", "onco/events/arrival"
T_STATE = "onco/events/state"   # checkpoint/restore reports (the pod that sends them is about to die)


def log(*a):
    print(f"[{ROLE}]", *a, flush=True)


# --- telemetry ----------------------------------------------------------------
STAGE_BUCKETS = [0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 7.5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 300]


def telemetry():
    """OTLP metrics to the node's OTel agent (OTEL_* env vars), like qos-app."""
    from opentelemetry import metrics
    if not env("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return metrics.get_meter("onco")          # no-op meter (local tests)
    from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
    from opentelemetry.sdk.resources import Resource
    views = [View(instrument_name=n, aggregation=ExplicitBucketHistogramAggregation(STAGE_BUCKETS))
             for n in ("onco.stage.duration", "onco.e2e.duration", "onco.analysis.duration")]
    provider = MeterProvider(
        resource=Resource.create({"service.instance.id": f"{socket.gethostname()}-{os.getpid()}"}),
        metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())], views=views)
    metrics.set_meter_provider(provider)
    TELEMETRY["provider"] = provider
    return metrics.get_meter("onco")


TELEMETRY = {}


# --- messages -------------------------------------------------------------------
def pack(header, body=b""):
    h = json.dumps(header, separators=(",", ":")).encode()
    return struct.pack("!I", len(h)) + h + body


def unpack(payload):
    n = struct.unpack("!I", payload[:4])[0]
    return json.loads(payload[4:4 + n]), payload[4 + n:]


def stamp(header, t_in, t_out=None):
    header.setdefault("trace", []).append([ROLE, round(t_in, 4), round(t_out or time.time(), 4)])
    return header


class Bus:
    """MQTT v5 client: QoS 1, persistent session (stable client id), optional manual ack."""

    def __init__(self, client_id, subscriptions=(), on_message=None, receive_max=None, manual_ack=False):
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                                  protocol=mqtt.MQTTv5, manual_ack=manual_ack)
        self.subscriptions, self.handler = list(subscriptions), on_message
        self.connected = threading.Event()
        props = Properties(PacketTypes.CONNECT)
        props.SessionExpiryInterval = 3600        # queue for us while we are away (migration)
        if receive_max:
            props.ReceiveMaximum = receive_max    # at most this many unacked messages in flight
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = lambda *a: self.connected.clear()
        if on_message:
            self.client.on_message = lambda c, u, m: on_message(m)
        self.client.reconnect_delay_set(1, 5)
        while True:
            try:
                self.client.connect(MQTT_HOST, MQTT_PORT, keepalive=30, clean_start=False, properties=props)
                break
            except OSError as e:
                log(f"broker not reachable ({e}); retrying")
                time.sleep(2)
        self.client.loop_start()
        self.connected.wait(30)

    def _on_connect(self, client, userdata, flags, reason, properties):
        log(f"connected to {MQTT_HOST} ({reason}, session present={flags.session_present})")
        for t in self.subscriptions:
            client.subscribe(t, qos=1)
        self.connected.set()

    def publish(self, topic, payload):
        return self.client.publish(topic, payload, qos=1)

    def ack(self, msg):
        self.client.ack(msg.mid, msg.qos)

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


# --- archive (object store over HTTP) --------------------------------------------
def archive_get(key, timeout=10):
    try:
        with urllib.request.urlopen(f"{ARCHIVE_URL}/{key}", timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def archive_put(key, data, timeout=30):
    req = urllib.request.Request(f"{ARCHIVE_URL}/{key}", data=data, method="PUT")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        r.read()


def run_archive():
    store, lock = {}, threading.Lock()
    meter = telemetry()
    objects = meter.create_up_down_counter("onco.archive.objects")
    stored = meter.create_counter("onco.archive.bytes", unit="By")

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/health":
                self._send(200, b"ok")
                return
            with lock:
                data = store.get(self.path)
            self._send(200, data) if data is not None else self._send(404, b"")

        def do_PUT(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            with lock:
                if self.path not in store:
                    objects.add(1)
                store[self.path] = data
            stored.add(len(data))
            self._send(204, b"")

        def _send(self, code, data):
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = http.server.ThreadingHTTPServer(("0.0.0.0", 8080), H)
    log("archive listening on :8080")
    srv.serve_forever()


# --- scanner ------------------------------------------------------------------
def phantom(rng, slices, px, nodule):
    """Synthetic CT-like volume (uint16): noise + a sphere for a nodule."""
    vol = rng.normal(1000, 40, size=(slices, px, px)).astype(np.uint16)
    if nodule:
        z, y, x = (rng.integers(px // 4, 3 * px // 4) for _ in range(3))
        z = min(z, slices - 1)
        r = int(nodule)
        zz, yy, xx = np.ogrid[:slices, :px, :px]
        vol[(zz - z) ** 2 + (yy - y) ** 2 + (xx - x) ** 2 <= r * r] += 400
    return vol


def schedule_rate(schedule):
    """k6 ramping-arrival-rate semantics: linear between stage targets. Returns rate(t), end."""
    points, t = [(0.0, float(schedule["start_rate"]))], 0.0
    for st in schedule["stages"]:
        t += float(str(st["duration"]).rstrip("s"))
        points.append((t, float(st["target"])))

    def rate(now):
        for (t0, r0), (t1, r1) in zip(points, points[1:]):
            if t0 <= now <= t1:
                return r0 + (r1 - r0) * ((now - t0) / (t1 - t0) if t1 > t0 else 1.0)
        return 0.0
    return rate, t


def run_scanner():
    seed = int(env("SEED", "1"))
    schedule = json.load(open(env("SCHEDULE_FILE", "/config/schedule.json")))
    per_min = float(env("RATE_SCALE", "1"))        # schedule unit -> studies per minute
    slices, px = int(env("SLICES", "64")), int(env("SLICE_PX", "128"))
    scan_s = float(env("SCAN_S", "2"))
    urgent_frac = float(env("URGENT_FRACTION", "0.2"))
    patients = int(env("PATIENTS", "40"))
    rate, end = schedule_rate(schedule)
    rng = random.Random(seed)
    bus = Bus(f"onco-scanner-{NODE}")
    log(f"seed={seed} duration={end:.0f}s slices={slices}x{px}x{px} scale={per_min}/min per unit")

    def scan(idx, study_id, patient, urgent):
        vrng = np.random.default_rng([seed, idx])
        vol = phantom(vrng, slices, px, nodule=(4 + 3 * vrng.random()) if urgent else 0)
        t_start = time.time()
        bus.publish(T_ARRIVALS, pack({"study_id": study_id, "t_arrival": t_start, "urgent": urgent}))
        for k in range(slices):
            hdr = {"study_id": study_id, "patient_id": patient, "patient_name": f"SYNTH^{patient}",
                   "urgent": urgent, "slice": k, "n_slices": slices, "px": px, "t_arrival": t_start}
            if k == slices - 1:
                stamp(hdr, t_start)
            bus.publish(T_RAW, pack(hdr, vol[k].tobytes()))
            time.sleep(scan_s / slices)

    # Arrivals: non-homogeneous Poisson process by thinning, seeded.
    rmax = max([schedule["start_rate"]] + [s["target"] for s in schedule["stages"]]) * per_min / 60
    t0, t, idx = time.time(), 0.0, 0
    while True:
        t += rng.expovariate(rmax)
        if t > end:
            break
        accept = rng.random() < (rate(t) * per_min / 60) / rmax
        patient = f"P{rng.randrange(patients):03d}"
        urgent = rng.random() < urgent_frac
        if not accept:
            continue
        idx += 1
        time.sleep(max(0.0, t0 + t - time.time()))
        threading.Thread(target=scan, args=(idx, f"S{seed}-{idx:05d}", patient, urgent), daemon=True).start()
    time.sleep(scan_s + 3)                                    # last studies finish and flush
    bus.close()
    log(json.dumps({"scanner_summary": {"seed": seed, "studies": idx, "duration_s": round(end)}}))


# --- ingest -------------------------------------------------------------------
def run_ingest():
    meter = telemetry()
    msgs = meter.create_counter("onco.messages")

    def on_msg(m):
        t_in = time.time()
        hdr, body = unpack(m.payload)
        hdr.pop("patient_name", None)                       # de-identification
        out = zlib.compress(body, 1)
        if hdr["slice"] == hdr["n_slices"] - 1:
            stamp(hdr, t_in)
        bus.publish(T_CLEAN, pack(hdr, out))
        msgs.add(1, {"component": ROLE})

    bus = Bus("onco-ingest", [T_RAW], on_msg)
    wait_forever()


# --- assembler ----------------------------------------------------------------
def run_assembler():
    meter = telemetry()
    from opentelemetry.metrics import Observation
    partial, lock = {}, threading.Lock()
    meter.create_observable_gauge("onco.assembler.partial_studies",
                                  callbacks=[lambda o: [Observation(len(partial))]])

    def on_msg(m):
        t_in = time.time()
        hdr, body = unpack(m.payload)
        with lock:
            st = partial.setdefault(hdr["study_id"], {"slices": {}, "hdr": None})
            st["slices"][hdr["slice"]] = body
            if "trace" in hdr:
                st["hdr"] = hdr
            done = len(st["slices"]) == hdr["n_slices"] and st["hdr"] is not None
            if done:
                partial.pop(hdr["study_id"])
        if not done:
            return
        h = st["hdr"]
        parts = [st["slices"][k] for k in range(h["n_slices"])]
        h["sizes"] = [len(p) for p in parts]
        stamp(h, t_in)
        bus.publish(T_STUDIES, pack(h, b"".join(parts)))

    bus = Bus("onco-assembler", [T_CLEAN], on_msg)
    wait_forever()


# --- analysis -----------------------------------------------------------------
def analyse(body, sizes, px, prior, cpu_s):
    """Worker process: decompress, segment (threshold), compare with the prior,
    and keep doing real filtering work until cpu_s of CPU time is used."""
    start = time.process_time()
    vol, off = [], 0
    for s in sizes:
        vol.append(np.frombuffer(zlib.decompress(body[off:off + s]), dtype=np.uint16).reshape(px, px))
        off += s
    vol = np.stack(vol).astype(np.float32)
    mask = vol > 1200
    nodule_vox = int(mask.sum())
    small = vol[::2, ::2, ::2]
    while time.process_time() - start < cpu_s:                # synthetic model inference
        small = 0.5 * small + 0.125 * (np.roll(small, 1, 0) + np.roll(small, -1, 0)
                                       + np.roll(small, 1, 1) + np.roll(small, -1, 1))
    prior_vox = None
    if prior is not None:
        prior_vox = int(np.frombuffer(prior[:8], dtype=np.int64)[0])
    new_prior = np.array([nodule_vox], dtype=np.int64).tobytes() + small.astype(np.float16).tobytes()
    change = None if prior_vox in (None, 0) else (nodule_vox - prior_vox) / prior_vox
    return nodule_vox, change, new_prior, time.process_time() - start


def run_analysis():
    workers = int(env("WORKERS", "2"))
    cpu_s = float(env("ANALYSIS_CPU_S", "4"))
    checkpoint = env("CHECKPOINT", "1") == "1"
    meter = telemetry()
    from opentelemetry.metrics import Observation
    dur = meter.create_histogram("onco.analysis.duration", unit="s")
    cache_ev = meter.create_counter("onco.cache")
    ckpt_bytes = meter.create_histogram("onco.checkpoint.bytes", unit="By")
    ckpt_time = meter.create_histogram("onco.checkpoint.duration", unit="s")
    cache, lock = {}, threading.Lock()
    meter.create_observable_gauge("onco.cache.entries", callbacks=[lambda o: [Observation(len(cache))]])
    meter.create_observable_gauge("onco.cache.bytes",
                                  callbacks=[lambda o: [Observation(sum(len(v) for v in cache.values()))]])

    if checkpoint:                                            # warm start after a migration
        t = time.time()
        try:
            blob = archive_get("checkpoint/analysis", timeout=60)
        except Exception as e:
            blob, _ = None, log(f"checkpoint restore failed: {e!r}")
        if blob:
            cache.update(load_cache(blob))
            ckpt_time.record(time.time() - t, {"op": "restore"})
            ckpt_bytes.record(len(blob), {"op": "restore"})
            restored = {"op": "restore", "bytes": len(blob), "seconds": round(time.time() - t, 3),
                        "entries": len(cache), "node": NODE}
            log(f"restored {len(cache)} priors ({len(blob) / 2**20:.1f} MiB) in {time.time() - t:.2f}s")

    # forkserver: the MQTT and telemetry threads already run; plain fork would copy them
    pool = ProcessPoolExecutor(workers, mp_context=__import__("multiprocessing").get_context("forkserver"))
    stopping = threading.Event()

    def on_msg(m):
        if stopping.is_set():
            return                                            # not acked: redelivered to the next pod
        t_in = time.time()
        hdr, body = unpack(m.payload)
        pid = hdr["patient_id"]
        with lock:
            prior = cache.get(pid)
        source = "hit" if prior is not None else None
        if prior is None:
            try:
                prior = archive_get(f"priors/{pid}")
            except Exception as e:
                log(f"archive error: {e!r}")
            source = "miss" if prior is not None else "new"   # new = first study of the patient
        cache_ev.add(1, {"result": source})
        fut = pool.submit(analyse, body, hdr["sizes"], hdr["px"], prior, cpu_s)

        def done(f):
            try:
                vox, change, new_prior, used = f.result()
            except Exception as e:
                log(f"analysis failed: {e!r}")
                bus.ack(m)
                return
            with lock:
                cache[pid] = new_prior
            threading.Thread(target=lambda: safe_put(f"priors/{pid}", new_prior), daemon=True).start()
            dur.record(used)
            out = {k: hdr[k] for k in ("study_id", "patient_id", "urgent", "t_arrival", "trace")}
            out.update({"nodule_voxels": vox, "change_vs_prior": change, "cache": source,
                        "suspicious": vox > 50, "analysis_node": NODE})
            stamp(out, t_in)
            bus.publish(T_FINDINGS, pack(out))
            bus.ack(m)
        fut.add_done_callback(done)

    def on_term(*_):
        stopping.set()
        if checkpoint:
            t = time.time()
            with lock:
                blob = dump_cache(cache)
            try:
                archive_put("checkpoint/analysis", blob, timeout=25)
                ckpt_time.record(time.time() - t, {"op": "save"})
                ckpt_bytes.record(len(blob), {"op": "save"})
                bus.publish(T_STATE, pack({"op": "save", "bytes": len(blob), "seconds": round(time.time() - t, 3),
                                           "entries": len(cache), "node": NODE})).wait_for_publish(5)
                log(f"checkpoint: {len(cache)} priors ({len(blob) / 2**20:.1f} MiB) in {time.time() - t:.2f}s")
            except Exception as e:
                log(f"checkpoint failed: {e!r}")
        if "provider" in TELEMETRY:
            TELEMETRY["provider"].force_flush(5000)
        bus.close()
        os._exit(0)

    signal.signal(signal.SIGTERM, on_term)
    bus = Bus("onco-analysis", [T_STUDIES], on_msg, receive_max=workers * 2, manual_ack=True)
    if checkpoint and "restored" in locals():
        bus.publish(T_STATE, pack(restored))
    wait_forever()


def safe_put(key, data):
    try:
        archive_put(key, data)
    except Exception as e:
        log(f"archive put failed: {e!r}")


def dump_cache(cache):
    buf = io.BytesIO()
    for k, v in cache.items():
        kb = k.encode()
        buf.write(struct.pack("!HI", len(kb), len(v)) + kb + v)
    return buf.getvalue()


def load_cache(blob):
    out, off = {}, 0
    while off < len(blob):
        kl, vl = struct.unpack("!HI", blob[off:off + 6])
        off += 6
        out[blob[off:off + kl].decode()] = blob[off + kl:off + kl + vl]
        off += kl + vl
    return out


# --- triage: alerts + the application QoS ------------------------------------------
def run_triage():
    slo = float(env("SLO_S", "30"))
    window = float(env("QOS_WINDOW_S", "30"))
    backlog_ref = float(env("BACKLOG_REF", "3"))
    lag = float(env("PIPELINE_LAG_S", "10"))    # nominal pipeline latency, for the throughput term
    lost_after = float(env("LOST_AFTER_S", "300"))
    w = json.loads(env("QOS_WEIGHTS", '{"latency": 0.4, "throughput": 0.3, "backlog": 0.2, "freshness": 0.1}'))
    meter = telemetry()
    from opentelemetry.metrics import Observation
    stage = meter.create_histogram("onco.stage.duration", unit="s")
    e2e = meter.create_histogram("onco.e2e.duration", unit="s")
    studies = meter.create_counter("onco.studies")
    state_bytes = meter.create_counter("onco.state.bytes", unit="By")       # state moved (cost J)
    state_seconds = meter.create_counter("onco.state.seconds", unit="s")
    state_ops = meter.create_counter("onco.state.ops")
    lock = threading.Lock()
    inflight = {}                                   # study_id -> t_arrival
    arrived, completed = deque(), deque()           # (t, ...) within the window
    state = {"qos": 1.0, "terms": {k: 1.0 for k in w}}

    def on_msg(m):
        now = time.time()
        hdr, _ = unpack(m.payload)
        if m.topic == T_STATE:
            attrs = {"op": hdr["op"]}
            state_bytes.add(hdr["bytes"], attrs)
            state_seconds.add(hdr["seconds"], attrs)
            state_ops.add(1, attrs)
            log(f"state {hdr['op']}: {hdr['bytes'] / 2**20:.1f} MiB, {hdr['entries']} priors, "
                f"{hdr['seconds']:.2f}s on {hdr['node']}")
            return
        if m.topic == T_ARRIVALS:
            with lock:
                inflight[hdr["study_id"]] = hdr["t_arrival"]
                arrived.append((now,))
            studies.add(1, {"event": "arrived"})
            return
        trace = hdr.get("trace", [])
        prev = hdr["t_arrival"]
        for comp, t_in, t_out in trace:              # time since the previous stage published
            stage.record(max(0.0, t_out - prev), {"component": comp})
            prev = t_out
        lat = now - hdr["t_arrival"]
        e2e.record(lat, {"urgent": str(hdr["urgent"]).lower()})
        studies.add(1, {"event": "completed"})
        with lock:
            inflight.pop(hdr["study_id"], None)
            completed.append((now, lat, hdr.get("cache")))
        if hdr.get("suspicious") and hdr.get("urgent"):
            bus.publish(T_ALERTS, pack({"study_id": hdr["study_id"], "latency_s": round(lat, 2)}))

    def qos_loop():
        while True:
            time.sleep(5)
            now = time.time()
            with lock:
                while arrived and arrived[0][0] < now - window - lag:
                    arrived.popleft()
                while completed and completed[0][0] < now - window:
                    completed.popleft()
                for sid, ta in list(inflight.items()):
                    if now - ta > lost_after:
                        inflight.pop(sid)
                        studies.add(1, {"event": "lost"})
                lats = sorted(c[1] for c in completed)
                oldest = max((now - ta for ta in inflight.values()), default=0.0)
                # arrivals one pipeline latency earlier are the ones that should be done by now
                a = sum(1 for x in arrived if x[0] < now - lag)
                c, backlog = len(completed), len(inflight)
                late = sum(1 for ta in inflight.values() if now - ta > slo / 2)
                hits = sum(1 for x in completed if x[2] == "hit")
                misses = sum(1 for x in completed if x[2] == "miss")
            p95 = lats[min(len(lats) - 1, int(math.ceil(0.95 * len(lats))) - 1)] if lats else 0.0
            worst = max(p95, oldest)
            terms = {
                "latency": min(1.0, slo / worst) if worst > 0 else 1.0,
                "throughput": min(1.0, c / a) if a else 1.0,
                "backlog": 1.0 / (1.0 + late / backlog_ref),   # studies already late, not normal work
                "freshness": hits / (hits + misses) if hits + misses else 1.0,
            }
            state["terms"] = terms
            state["qos"] = sum(w[k] * terms[k] for k in w) / sum(w.values())
            state["p95"], state["backlog"], state["late"] = p95, backlog, late

    meter.create_observable_gauge("onco.app.qos", callbacks=[lambda o: [Observation(state["qos"])]])
    # The same value under the application QoS contract (docs/scenario.md, section 2):
    # app_qos{app, domain}, labels from OTEL_RESOURCE_ATTRIBUTES (set by the scenario renderer).
    meter.create_observable_gauge("app.qos", callbacks=[lambda o: [Observation(state["qos"])]])
    meter.create_observable_gauge("onco.qos.term", callbacks=[
        lambda o: [Observation(v, {"term": k}) for k, v in state["terms"].items()]])
    meter.create_observable_gauge("onco.backlog", callbacks=[lambda o: [Observation(state.get("backlog", 0))]])
    threading.Thread(target=qos_loop, daemon=True).start()
    bus = Bus("onco-triage", [T_FINDINGS, T_ARRIVALS, T_STATE], on_msg)
    while True:
        time.sleep(15)
        log(f"qos={state['qos']:.2f} terms={ {k: round(v, 2) for k, v in state['terms'].items()} } "
            f"p95={state.get('p95', 0):.1f}s backlog={state.get('backlog', 0)} late={state.get('late', 0)}")


def wait_forever():
    if signal.getsignal(signal.SIGTERM) in (signal.SIG_DFL, None):   # keep a role's own handler
        signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    while True:
        time.sleep(3600)


ROLES = {"scanner": run_scanner, "ingest": run_ingest, "assembler": run_assembler,
         "analysis": run_analysis, "triage": run_triage, "archive": run_archive}

if __name__ == "__main__":
    if ROLE not in ROLES:
        sys.exit(f"ROLE must be one of {sorted(ROLES)} (got {ROLE!r})")
    ROLES[ROLE]()
