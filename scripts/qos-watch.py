"""Print QoS app metrics for edge-1 every 10 s (reads Prometheus)."""
import json
import time
import urllib.parse
import urllib.request

NODE = 'continuum_node="edge-1"'
BUCKET = f"app_request_duration_seconds_bucket{{{NODE}}}"
SUM = f"app_request_duration_seconds_sum{{{NODE}}}"
COUNT = f"app_request_duration_seconds_count{{{NODE}}}"

QUERIES = {
    "rps": f"sum(rate(app_requests_total{{{NODE}}}[15s]))",
    "p95": (
        "histogram_quantile(0.95, sum by (le) "
        f"(rate({BUCKET}[15s]))) * 1000"
    ),
    "mean": f"sum(rate({SUM}[15s])) / sum(rate({COUNT}[15s])) * 1000",
    "cpu": f"k8s_node_cpu_utilization_ratio{{{NODE}}}",
}


def query(expr):
    url = "http://localhost:9090/api/v1/query?query=" + urllib.parse.quote(expr)
    rows = json.load(urllib.request.urlopen(url))["data"]["result"]
    return float(rows[0]["value"][1]) if rows else float("nan")


print("time      rps     p95(ms)   mean(ms)  cpu(cores)")
for _ in range(24):
    v = {k: query(e) for k, e in QUERIES.items()}
    print(
        f"{time.strftime('%H:%M:%S')}  {v['rps']:5.1f}  {v['p95']:9.1f}"
        f"  {v['mean']:9.1f}  {v['cpu']:8.2f}",
        flush=True,
    )
    time.sleep(10)
