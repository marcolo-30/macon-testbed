"""`macon tools install | status`: the pinned external CLI tools (k3d, kubectl,
docker buildx) without sudo.

Versions, URLs and sha256 are in macon/tools.lock.yaml. A download is written
only when its sha256 matches the lock (atomic rename; otherwise nothing changes).
k3d and kubectl go to the venv's bin/ (else ~/.local/bin); `macon` puts that
folder first in its own PATH, so its commands use the pinned tools even when
the venv is not activated. buildx goes to Docker's user plugin folder.
Docker itself needs root and a service: it stays a prerequisite.
"""
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import yaml

LOCK = Path(__file__).with_name("tools.lock.yaml")
ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


class ToolsError(RuntimeError):
    pass


def load_lock(path=LOCK):
    raw = yaml.safe_load(Path(path).read_text()) or {}
    for name, t in raw.items():
        for k in ("version", "url", "dest", "file", "version_cmd", "sha256"):
            if not t.get(k):
                raise ToolsError(f"{path}: {name}: missing {k}")
        if t["dest"] not in ("bin", "docker-plugin"):
            raise ToolsError(f"{path}: {name}: dest must be bin or docker-plugin")
        for arch, h in t["sha256"].items():
            if not re.fullmatch(r"[0-9a-f]{64}", str(h)):
                raise ToolsError(f"{path}: {name}: sha256 of {arch} is not 64 hex digits")
    return raw


def arch(machine=None, system=None):
    system = system or platform.system()
    machine = (machine or platform.machine()).lower()
    if system != "Linux" or machine not in ARCHES:
        raise ToolsError(f"no pinned build for {system} {machine}: install k3d, kubectl and buildx "
                         "yourself (README, Prerequisites)")
    return ARCHES[machine]


def bin_dir():
    """The venv's bin/ when macon runs in a venv, else ~/.local/bin."""
    if sys.prefix != sys.base_prefix:
        return Path(sys.prefix) / "bin"
    return Path.home() / ".local" / "bin"


def plugin_dir():
    base = os.environ.get("DOCKER_CONFIG") or str(Path.home() / ".docker")
    return Path(base) / "cli-plugins"


def dest(tool):
    return (bin_dir() if tool["dest"] == "bin" else plugin_dir()) / tool["file"]


def add_to_path():
    """Put bin_dir() first in this process's PATH (inherited by every command
    macon runs), so a tool installed there wins over older ones."""
    d = str(bin_dir())
    parts = os.environ.get("PATH", "").split(os.pathsep)
    if Path(d).is_dir() and (not parts or parts[0] != d):
        os.environ["PATH"] = os.pathsep.join([d] + [p for p in parts if p != d])


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url, out):
    """Download url into the open binary file out (default downloader)."""
    with urllib.request.urlopen(url, timeout=60) as r:
        shutil.copyfileobj(r, out, 1 << 20)


def version_of(tool, run=subprocess.run):
    """First output line of the tool's version command ('' when missing or failing)."""
    try:
        p = run(tool["version_cmd"], capture_output=True, text=True, timeout=20)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""
    out = (p.stdout or "") + (p.stderr or "")
    return out.strip().splitlines()[0] if p.returncode == 0 and out.strip() else ""


def is_pinned(tool, version_line):
    return bool(re.search(re.escape(tool["version"]) + r"(?![\w.])", version_line))


def install(names=None, force=False, dry_run=False, log=print, lock=None, machine=None, fetcher=fetch):
    """Download, check and install the tools `names` (default: all). Returns the
    names installed. Raises ToolsError on a checksum mismatch (that tool and the
    ones after it are not written)."""
    lock = load_lock() if lock is None else lock
    names = list(names or lock)
    unknown = [n for n in names if n not in lock]
    if unknown:
        raise ToolsError(f"unknown tool {', '.join(unknown)} (tools: {', '.join(lock)})")
    a = arch(machine)
    done = []
    for name in names:
        t = lock[name]
        want, path = t["sha256"].get(a), dest(t)
        if not want:
            raise ToolsError(f"{name}: no sha256 for {a} in {LOCK.name}")
        if not force and path.is_file() and sha256_file(path) == want:
            log(f"  {name} {t['version']}: already installed ({path})")
            continue
        url = t["url"].format(version=t["version"], arch=a)
        log(f"  {name} {t['version']}: {url} -> {path}")
        if dry_run:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{t['file']}.", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as out:
                fetcher(url, out)
            got = sha256_file(tmp)
            if got != want:
                raise ToolsError(f"{name}: sha256 mismatch for {url}: got {got}, expected {want} "
                                 "(nothing written)")
            os.chmod(tmp, 0o755)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        done.append(name)
    return done


def status(lock=None, log=print, which=shutil.which, run=subprocess.run):
    """One line per tool: where it resolves, its version, and whether it is the
    pinned one. Returns the names that are missing or not pinned."""
    lock = load_lock() if lock is None else lock
    off = []
    for name, t in lock.items():
        exe = which(t["version_cmd"][0]) if t["dest"] == "bin" else str(dest(t))
        line = version_of(t, run) if exe else ""
        if not line:
            log(f"  MISSING  {name} (pinned {t['version']}): `macon tools install {name}`")
            off.append(name)
        elif is_pinned(t, line):
            log(f"  OK       {name} {t['version']} ({exe if t['dest'] == 'bin' else 'docker plugin'})")
        else:
            log(f"  OTHER    {name}: {line} ({exe}); pinned {t['version']}: `macon tools install {name}`")
            off.append(name)
    return off


def main(action, names=None, force=False, dry_run=False, log=print):
    if action == "status":
        log(f"tools (pinned in {LOCK.name}; install folder {bin_dir()}):")
        status(log=log)
        return 0
    log(f"installing pinned tools ({arch()}; no sudo needed):")
    on_path = str(bin_dir()) in os.environ.get("PATH", "").split(os.pathsep)
    done = install(names, force=force, dry_run=dry_run, log=log)
    if dry_run:
        return 0
    if done:
        log(f"installed: {', '.join(done)}")
    if not on_path:
        how = "activate the venv" if sys.prefix != sys.base_prefix else f"add {bin_dir()} to your PATH"
        log(f"note: macon finds them by itself; to type k3d / kubectl in this shell, {how}")
    log("check: macon doctor")
    return 0
