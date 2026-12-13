"""Quiet external commands (docker build, k3d image import, k3d cluster create,
docker compose up, kubectl apply ...).

By default their output is captured, not shown: the CLI prints its own short
progress lines, and a command that fails shows its last lines. `macon -v` (or
MACON_VERBOSE=1, inherited by child processes) streams everything, as before.
"""
import os
import subprocess
import sys

TAIL = 20      # lines of a failed command's output shown when quiet


def verbose():
    return os.environ.get("MACON_VERBOSE", "") not in ("", "0")


def set_verbose(on=True):
    if on:
        os.environ["MACON_VERBOSE"] = "1"


def show_tail(cmd, code, output, err=None):
    """The last TAIL lines of a failed command (on stderr)."""
    err = err or sys.stderr
    lines = (output or "").rstrip().splitlines()
    shown = lines[-TAIL:]
    more = f", last {len(shown)} of {len(lines)} lines" if len(lines) > len(shown) else ""
    print(f"    $ {' '.join(map(str, cmd))}  (exit {code}{more}; `macon -v` shows everything)", file=err)
    for line in shown:
        print(f"    | {line}", file=err)


def run(cmd, check=True, input=None, **kw):
    """subprocess.run that streams only in verbose mode; raises CalledProcessError
    on failure when check (after showing the output's tail, when quiet)."""
    if verbose():
        return subprocess.run(cmd, check=check, input=input, text=True, **kw)
    from macon import progress
    with progress.activity(*progress.describe(cmd)):       # a spinner on a terminal (macon/progress.py)
        p = subprocess.run(cmd, input=input, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
    if check and p.returncode != 0:
        show_tail(cmd, p.returncode, p.stdout)
        raise subprocess.CalledProcessError(p.returncode, cmd, output=p.stdout)
    return p
