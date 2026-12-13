"""Progress of the long steps, for the person at the terminal.

- bar(label, total_s): a waiting step whose length is known (settling, the load,
  the recovery): `    load  [########------------]  41%  4m19s / 10m31s`.
- activity(label, typical): a command whose length is not known (k3d cluster
  create, docker build, apt-get): a spinner with the elapsed time and the usual
  duration; the line is replaced by `done in 1m40s` when it ends.

On a terminal the line is redrawn in place. When the output is not a terminal
(a log file, tee, CI) nothing is redrawn: bars print one line per quarter and
activities print nothing, so logs stay short. `macon -v` (MACON_VERBOSE) streams
the commands' own output instead, so activities stay silent then.
MACON_NO_PROGRESS=1 turns every progress line off.
"""
import os
import shutil
import sys
import threading
import time
from contextlib import contextmanager

WIDTH = 24
SPIN = "|/-\\"


def enabled():
    return os.environ.get("MACON_NO_PROGRESS", "") in ("", "0")


def interactive(stream=None):
    stream = stream or sys.stdout
    return enabled() and hasattr(stream, "isatty") and stream.isatty()


def fmt(seconds):
    s = int(max(0, seconds))
    if s >= 3600:
        return f"{s // 3600}h{s % 3600 // 60:02d}m"
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def bar_line(label, done_s, total_s):
    frac = min(1.0, done_s / total_s) if total_s > 0 else 1.0
    n = int(round(frac * WIDTH))
    # past the planned length: still waiting for it to finish (k6 lets requests in flight end)
    over = f"  finishing, +{fmt(done_s - total_s)}" if done_s > total_s else ""
    return f"    {label}  [{'#' * n}{'-' * (WIDTH - n)}] {int(frac * 100):3d}%  {fmt(done_s)} / {fmt(total_s)}{over}"


def fit(line, stream):
    """Cut a line redrawn in place to the terminal width: a wrapped line cannot be
    redrawn (\r goes back to the start of the last row only)."""
    cols = shutil.get_terminal_size((80, 24)).columns
    return line if len(line) < cols else line[:max(10, cols - 1)]


class Bar:
    """bar.update(done_s) as often as you like; close() ends the line."""

    def __init__(self, label, total_s, stream=None, clock=None):
        self.label, self.total_s = label, total_s
        self.stream = stream or sys.stdout
        self.tty = interactive(self.stream)
        self.on = enabled()
        self.quarter = 0
        self.clock = clock or time.monotonic
        self.start = self.clock()
        self.last = ""

    def update(self, done_s=None):
        if not self.on:
            return
        done_s = self.clock() - self.start if done_s is None else done_s
        line = bar_line(self.label, done_s, self.total_s)
        if self.tty:
            if line != self.last:
                self.stream.write("\r\033[K" + fit(line, self.stream))
                self.stream.flush()
                self.last = line
        else:
            q = min(4, int(4 * done_s / self.total_s)) if self.total_s > 0 else 4
            if q > self.quarter:
                self.quarter = q
                self.stream.write(line + "\n")
                self.stream.flush()

    def waiting(self, why, waited_s):
        """Before the timed part starts (e.g. k6 not running yet): a line without a bar."""
        if not self.on:
            return
        line = f"    {self.label}  waiting: {why}  {fmt(waited_s)}"
        if self.tty:
            if line != self.last:
                self.stream.write("\r\033[K" + fit(line, self.stream))
                self.stream.flush()
                self.last = line
        elif not getattr(self, "said_waiting", False):
            self.said_waiting = True
            self.stream.write(f"    {self.label}  waiting: {why}\n")
            self.stream.flush()

    def close(self):
        if self.on and self.tty and self.last:
            self.stream.write("\n")
            self.stream.flush()
            self.last = ""


class Count:
    """Progress over a number of items (image downloads): count.step(note) per item done.
    `    images  [##########--------------]  40%  2/5  grafana/k6 on server-0  0m41s`"""

    def __init__(self, label, total, stream=None, clock=None):
        self.label, self.total, self.done = label, total, 0
        self.stream = stream or sys.stdout
        self.tty, self.on = interactive(self.stream), enabled()
        self.clock = clock or time.monotonic
        self.start = self.clock()
        self.drawn = False
        self.draw("")

    def line(self, note):
        frac = self.done / self.total if self.total else 1.0
        n = int(round(frac * WIDTH))
        return (f"    {self.label}  [{'#' * n}{'-' * (WIDTH - n)}] {int(frac * 100):3d}%  {self.done}/{self.total}"
                f"  {fmt(self.clock() - self.start)}" + (f"  {note}" if note else ""))

    def draw(self, note):
        if not self.on:
            return
        if self.tty:
            self.stream.write("\r\033[K" + fit(self.line(note), self.stream))
            self.drawn = True
        elif self.done:
            self.stream.write(self.line(note) + "\n")
        self.stream.flush()

    def step(self, note=""):
        self.done += 1
        self.draw(note)

    def close(self):
        if self.on and self.tty and self.drawn:
            self.stream.write("\n")
            self.stream.flush()
            self.drawn = False


def wait(label, seconds, sleep=None, stream=None, step_s=1.0):
    """time.sleep(seconds) with a bar."""
    sleep = sleep or time.sleep
    b = Bar(label, seconds, stream=stream)
    end = b.start + seconds
    try:
        while True:
            left = end - b.clock()
            if left <= 0:
                break
            b.update()
            sleep(min(step_s, left))
        b.update(seconds)
    finally:
        b.close()


@contextmanager
def activity(label, typical="", stream=None):
    """A spinner with the elapsed time while the block runs (terminal only, and
    only when the commands' own output is not streamed: not with `macon -v`)."""
    from macon import proc
    stream = stream or sys.stdout
    if not interactive(stream) or proc.verbose():
        yield
        return
    stop = threading.Event()
    start = time.monotonic()
    usual = f" (usually {typical})" if typical else ""

    def spin():
        i = 0
        while not stop.wait(0.5 if i else 2.0):          # quiet for the first 2 s: short commands show nothing
            stream.write("\r\033[K" + fit(f"    {SPIN[i % 4]} {label}  {fmt(time.monotonic() - start)}{usual}", stream))
            stream.flush()
            i += 1
        if i:
            stream.write(f"\r\033[K    {label}: done in {fmt(time.monotonic() - start)}\n")
            stream.flush()

    t = threading.Thread(target=spin, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join()


# Usual durations of the slow commands macon runs quietly (macon/proc.py)
TYPICAL = (
    (("k3d", "cluster", "create"), "1-3 min"),
    (("k3d", "cluster", "delete"), "under 1 min"),
    (("k3d", "image", "import"), "under 1 min"),
    (("docker", "build"), "1-5 min the first time, seconds after"),
    (("docker", "compose", "up"), "a few minutes the first time (downloads images)"),
    (("apt-get", "install"), "1-3 min"),
    (("apt-get", "update"), "under 1 min"),
    (("sh",), "2-4 min"),                     # Docker's get.docker.com script
)


def describe(cmd):
    """(label, typical) of a command line."""
    args = [str(a) for a in cmd if not str(a).startswith("-")]
    while args and (args[0] in ("sudo", "env") or "=" in args[0]):     # sudo env VAR=x apt-get ...
        args = args[1:]
    for prefix, typical in TYPICAL:
        if tuple(args[:len(prefix)]) == prefix:
            return " ".join(prefix), typical
    label = " ".join(args[:3])
    return (label[:47] + "...") if len(label) > 50 else label, ""
