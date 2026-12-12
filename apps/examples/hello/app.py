"""hello: the smallest MACON app (stdlib HTTP server + the SDK in apps/sdk/python).

Every component of apps/examples/hello.yaml runs this program:
  GET /work    burns WORK_MS of CPU time (or ?cpu_ms=N), then, if DOWNSTREAM_URL is
               set, calls it; 200, or 502 when the downstream call failed
  GET /health  200 (readiness probe; not measured)
Environment: PORT (default 8080), WORK_MS (default 10), DOWNSTREAM_URL, WORKERS
(processes sharing the port with SO_REUSEPORT, default 2: one Python process uses at
most one core), plus the MACON_* / QOS_* / OTEL_* variables macon sets
(apps/sdk/README.md). Each process exports its own series (app_qos is averaged).
"""
import os
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from macon_app import MaconApp

macon = None                                            # one MaconApp per process (after fork)
WORK_MS = float(os.environ.get("WORK_MS", "10"))
DOWNSTREAM = os.environ.get("DOWNSTREAM_URL", "")


def burn(ms):
    """Spend `ms` of CPU time, so the node's CPU quota slows it down."""
    end = time.thread_time() + ms / 1000.0
    x = 0
    while time.thread_time() < end:
        for i in range(1000):
            x += i * i
    return x


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/health":
            return self.reply(200, b"ok")
        if url.path != "/work":
            return self.reply(404, b"not found")
        with macon.request() as req:
            ms = float(parse_qs(url.query).get("cpu_ms", [WORK_MS])[0])
            burn(ms)
            if DOWNSTREAM:
                with req.waiting():
                    try:
                        with urllib.request.urlopen(DOWNSTREAM, timeout=30) as r:
                            r.read()
                    except (urllib.error.URLError, OSError):
                        req.fail()
            self.reply(200 if req.ok else 502, b"done")

    def reply(self, code, body):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass                                   # no access log


class Server(ThreadingHTTPServer):
    allow_reuse_port = True                    # every worker process binds the same port
    daemon_threads = True


def serve(port):
    global macon
    macon = MaconApp(app="hello", component="front")    # fallbacks: macon sets the real ones
    print(f"[hello {os.getpid()}] {macon.component} entry={macon.entry} on :{port} work={WORK_MS}ms "
          f"downstream={DOWNSTREAM or '-'}", flush=True)
    Server(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    children = []
    for _ in range(max(1, int(os.environ.get("WORKERS", "2"))) - 1):
        pid = os.fork()
        if pid == 0:
            serve(port)
            os._exit(0)
        children.append(pid)
    serve(port)
