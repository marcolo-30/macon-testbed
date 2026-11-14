"""Network probe: TCP connect time (~1 RTT) from this node to every other continuum node.

Every pod also runs a tiny TCP server (hostPort) so that peers can probe it.
Peers are discovered through the Kubernetes API (nodes labeled continuum/name).
Metrics go through OTLP to the node-local OTel agent, which adds continuum.node
(the SOURCE node); this probe only adds the destination (peer.node, peer.tier).
"""
import asyncio
import json
import os
import ssl
import time
import urllib.request

from opentelemetry import metrics
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource

PORT = int(os.getenv("PROBE_PORT", "9100"))
INTERVAL = float(os.getenv("PROBE_INTERVAL_S", "2"))
TIMEOUT = float(os.getenv("PROBE_TIMEOUT_S", "2"))
REFRESH = float(os.getenv("PEER_REFRESH_S", "30"))
SELF_NODE = os.environ["K8S_NODE_NAME"]
SA = "/var/run/secrets/kubernetes.io/serviceaccount"
BUCKETS = [0.001, 0.002, 0.005, 0.01, 0.015, 0.02, 0.03, 0.04, 0.05, 0.06, 0.08, 0.1, 0.15, 0.25, 0.5, 1, 2]

provider = MeterProvider(
    resource=Resource.create({"service.instance.id": os.getenv("HOSTNAME", "netprobe")}),
    metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())],
    views=[View(instrument_name="netprobe.rtt", aggregation=ExplicitBucketHistogramAggregation(BUCKETS))],
)
metrics.set_meter_provider(provider)
meter = metrics.get_meter("netprobe")
rtt = meter.create_histogram("netprobe.rtt", unit="s", description="TCP connect time to a peer node (~1 RTT)")
failures = meter.create_counter("netprobe.failures", description="Failed probes")


def discover_peers():
    """List the other continuum nodes (those labeled continuum/name) with their IPs."""
    token = open(f"{SA}/token").read()
    ctx = ssl.create_default_context(cafile=f"{SA}/ca.crt")
    req = urllib.request.Request(
        "https://kubernetes.default.svc/api/v1/nodes",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(req, context=ctx, timeout=5) as r:
        items = json.load(r)["items"]
    peers = []
    for n in items:
        meta = n["metadata"]
        labels = meta.get("labels", {})
        name = labels.get("continuum/name")
        if not name or meta["name"] == SELF_NODE:
            continue
        ip = next((a["address"] for a in n["status"]["addresses"] if a["type"] == "InternalIP"), None)
        if ip:
            peers.append({"node": name, "tier": labels.get("continuum/tier", ""), "ip": ip})
    return peers


async def probe(peer):
    attrs = {"peer.node": peer["node"], "peer.tier": peer["tier"]}
    start = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(peer["ip"], PORT), TIMEOUT)
    except Exception:
        failures.add(1, attrs)
        return
    rtt.record(time.perf_counter() - start, attrs)
    try:
        writer.close()
        await writer.wait_closed()
    except Exception:
        pass


async def handle(reader, writer):
    writer.close()  # accept and close: the handshake is all we need


async def main():
    server = await asyncio.start_server(handle, "0.0.0.0", PORT)
    peers, last = [], 0.0
    async with server:
        while True:
            if not peers or time.monotonic() - last > REFRESH:
                try:
                    peers = await asyncio.to_thread(discover_peers)
                    print("peers:", [p["node"] for p in peers], flush=True)
                except Exception as e:
                    print("peer discovery failed:", e, flush=True)
                last = time.monotonic()
            await asyncio.gather(*(probe(p) for p in peers))
            await asyncio.sleep(INTERVAL)


if __name__ == "__main__":
    asyncio.run(main())
