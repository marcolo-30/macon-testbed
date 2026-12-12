"""Was the testbed alive during a run? Detects host stalls (sleep, freeze) after the fact.

When the host sleeps or the WSL/Docker VM freezes, every node container stops: the
network probes (tools/netprobe, one DaemonSet on every node, a probe every 2 s) stop
counting, while Prometheus, outside the cluster, keeps the last values of the other
metrics as if nothing happened. So a run is checked on the probes' sample rate over
its window: a stretch of at least `min_s` seconds where it falls below `frac` of the
run's median (or has no samples) is a stall, and the run is not valid for comparisons.
"""
import json
import statistics
import urllib.parse
import urllib.request

PROBE_RATE = "sum(rate(netprobe_rtt_seconds_count[30s]))"
STEP = 5


def find_stalls(points, step=STEP, frac=0.25, min_s=30):
    """points: [(t, value or None)] at a fixed step. [(start, end)] of the stalls."""
    vals = [v for _, v in points if v is not None]
    if not vals:
        return [(points[0][0], points[-1][0])] if points else []
    ref = statistics.median(vals)
    out, start = [], None
    for t, v in points:
        low = v is None or v < frac * ref
        if low and start is None:
            start = t
        elif not low and start is not None:
            if t - start >= min_s:
                out.append((start, t))
            start = None
    if start is not None and points[-1][0] + step - start >= min_s:
        out.append((start, points[-1][0] + step))
    return out


def probe_points(url, start, end, step=STEP):
    """The probes' sample rate from Prometheus, one point per step (None where missing)."""
    q = urllib.parse.urlencode({"query": PROBE_RATE, "start": start, "end": end, "step": step})
    body = json.load(urllib.request.urlopen(f"{url}/api/v1/query_range?{q}", timeout=60))
    res = body.get("data", {}).get("result", [])
    got = {int(float(t)): float(v) for t, v in res[0]["values"]} if res else {}
    first = int(start)
    return [(t, got.get(t)) for t in range(first, int(end) + 1, step)]


def check(url, start, end, step=STEP):
    """{"ok": bool, "stall_s": seconds, "stalls": [[start, end], ...]} for a run window (epoch s)."""
    stalls = find_stalls(probe_points(url, start, end, step), step)
    return {"ok": not stalls, "stall_s": sum(e - s for s, e in stalls),
            "stalls": [[s, e] for s, e in stalls], "signal": PROBE_RATE}
