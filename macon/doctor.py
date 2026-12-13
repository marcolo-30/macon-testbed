"""`macon doctor`: are the prerequisites of the testbed in place? (read-only)

The checks of scripts/preflight.sh (docker, compose v2, k3d, kubectl, curl,
python3 + PyYAML), plus: free ports of the management plane, memory, the
shared Docker network and WSL2 hints. One PASS / WARN / FAIL line each; the
exit code is 1 when anything FAILs.

Only reads: `docker info`, `docker compose version`, `docker ps`,
`docker network ls`, tool versions, /proc, and binding (then closing) the
ports on this machine.
"""
import platform
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from macon import paths, tools
from macon.infra import defaults

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
# Host ports the management plane publishes (compose.yaml): Grafana, OTLP gRPC, XMPP, Prometheus.
PORTS = {3000: "Grafana", 4317: "OTel Collector (OTLP gRPC)", 5222: "ejabberd (XMPP)", 9090: "Prometheus"}
PROJECT = "macon"                          # compose project name (compose.yaml)
MIN_RAM_MB, REC_RAM_MB = 4096, 8192        # 7 workers at rest use ~3.5 GiB; load tests need headroom
# Free disk where Docker keeps images and containers: below MIN a run can fill it
# (the kubelet then evicts pods); the paper suite adds results and Prometheus data.
MIN_DISK_GB, REC_DISK_GB = 10, 20


def run(cmd, timeout=20):
    """(returncode, stdout + stderr); 127 when the program is missing."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    return p.returncode, (p.stdout + p.stderr).strip()


def port_free(port):
    """True when nothing listens on the port (bind on all interfaces, as Docker publishes)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def published_ports(ps_ports):
    """Host ports in `docker ps --format {{.Ports}}` output ("0.0.0.0:4317-4318->4317-4318/tcp, ...")."""
    out = set()
    for m in re.finditer(r":(\d+)(?:-(\d+))?->", ps_ports):
        lo = int(m.group(1))
        out.update(range(lo, int(m.group(2) or lo) + 1))
    return out


def disk_free_gb(path):
    """Free GB on the filesystem of path (the nearest existing parent), None if unknown."""
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free / 1e9
    except OSError:
        return None


def mem_total_mb(meminfo="/proc/meminfo"):
    try:
        with open(meminfo, encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def is_wsl(version_file="/proc/version"):
    try:
        with open(version_file, encoding="utf-8") as f:
            return "microsoft" in f.read().lower()
    except OSError:
        return False


class Doctor:
    """The checks, with every side effect injectable (tests use fakes)."""

    def __init__(self, run=run, which=shutil.which, port_free=port_free, mem_total_mb=mem_total_mb,
                 is_wsl=is_wsl, workspace=None, network=defaults.DOCKER_NETWORK, out=print,
                 disk_free_gb=disk_free_gb):
        self.run, self.which, self.port_free = run, which, port_free
        self.mem_total_mb, self.is_wsl = mem_total_mb, is_wsl
        self.disk_free_gb = disk_free_gb
        self.docker_root = None        # where Docker keeps its data, from `docker info`
        self.workspace = Path(workspace) if workspace is not None else paths.workspace()
        self.network = network
        self.out = out
        self.results = []
        self.tools_lock = tools.load_lock()
        self.docker_mem_mb = None      # Docker's memory (Docker Desktop: the VM), from `docker info`

    def add(self, status, what, hint=""):
        self.results.append((status, what, hint))
        self.out(f"{status}  {what}" + (f"  -> {hint}" if hint else ""))

    # --- checks ------------------------------------------------------------------
    def python(self):
        v = sys.version_info
        if v < (3, 10):
            self.add(FAIL, f"python {platform.python_version()}", "macon-testbed needs Python >= 3.10")
        else:
            self.add(PASS, f"python {platform.python_version()}")
        try:
            import yaml
            self.add(PASS, f"PyYAML {getattr(yaml, '__version__', '?')}")
        except ImportError:
            self.add(FAIL, "PyYAML missing", "pip install macon-testbed (or pip install -r macon/requirements.txt)")

    def tool(self, name, version_cmd, hint, status_missing=FAIL, pinned=None):
        if not self.which(name):
            self.add(status_missing, f"{name} not found", hint)
            return False
        code, out = self.run(version_cmd)
        first = out.splitlines()[0] if out else ""
        what = f"{name}" + (f": {first}" if first else "")
        if code != 0:
            self.add(WARN, what, f"`{' '.join(version_cmd)}` exited {code}")
        elif pinned and not tools.is_pinned(self.tools_lock[pinned], out):
            v = self.tools_lock[pinned]["version"]
            self.add(WARN, f"{what} (tested: {v})", f"`macon tools install {pinned}` installs {v} (no sudo)")
        else:
            self.add(PASS, what)
        return True

    def docker(self):
        if not self.which("docker"):
            hint = ("enable Docker Desktop's WSL integration for this distro, or install Docker Engine"
                    if self.is_wsl() else "install Docker Engine + compose v2 (docs/paper-suite.md, section 1)")
            self.add(FAIL, "docker not found", hint)
            return False
        code, out = self.run(["docker", "info", "--format",
                              "{{.ServerVersion}} {{.NCPU}} {{.MemTotal}} {{.DockerRootDir}}"])
        if code != 0:
            if "permission denied" in out.lower():
                self.add(FAIL, "docker: permission denied for this user",
                         "sudo usermod -aG docker $USER, then log out and in (or `newgrp docker`)")
            else:
                self.add(FAIL, "docker daemon not reachable",
                         "start Docker Desktop" if self.is_wsl() else "sudo systemctl start docker")
            return False
        parts = out.split()
        self.add(PASS, f"docker daemon {parts[0] if parts else ''}".strip())
        if len(parts) >= 3 and parts[2].isdigit():
            self.docker_mem_mb = int(parts[2]) // (1024 * 1024)
        if len(parts) >= 4:
            self.docker_root = parts[3]
        code, out = self.run(["docker", "compose", "version", "--short"])
        if code == 0:
            self.add(PASS, f"docker compose v2 ({out.splitlines()[0] if out else '?'})")
        else:
            self.add(FAIL, "docker compose v2 plugin missing", "install Docker Engine + compose v2 (docs/paper-suite.md, section 1)")
        code, out = self.run(["docker", "buildx", "version"])
        if code == 0:
            self.add(PASS, f"docker buildx ({out.split()[1] if len(out.split()) > 1 else '?'})")
        else:
            self.add(WARN, "docker buildx missing: image builds use the deprecated legacy builder",
                     "`macon tools install buildx` (no sudo)")
        return True

    def ports(self, docker_ok):
        owned = set()
        if docker_ok:       # ports published by the macon compose project are expected when it runs
            code, out = self.run(["docker", "ps", "--filter", f"label=com.docker.compose.project={PROJECT}",
                                  "--format", "{{.Ports}}"])
            if code == 0:
                owned = published_ports(out)
        for port, what in PORTS.items():
            if port in owned:
                self.add(PASS, f"port {port} ({what}) used by the running management plane")
            elif self.port_free(port):
                self.add(PASS, f"port {port} ({what}) free")
            else:
                self.add(FAIL, f"port {port} ({what}) in use by another program",
                         "stop it, or the management plane cannot start")

    def memory(self):
        mem = self.docker_mem_mb or self.mem_total_mb()
        where = "Docker" if self.docker_mem_mb else "host"
        if mem is None:
            self.add(WARN, "memory: unknown")
        elif mem < MIN_RAM_MB:
            self.add(FAIL, f"memory: {mem} MB ({where})", f"at least {MIN_RAM_MB} MB; {REC_RAM_MB}+ recommended")
        elif mem < REC_RAM_MB:
            hint = "raise memory= in %UserProfile%\\.wslconfig" if self.is_wsl() else "use a smaller topology"
            self.add(WARN, f"memory: {mem} MB ({where}), below {REC_RAM_MB} MB", hint)
        else:
            self.add(PASS, f"memory: {mem} MB ({where})")

    def disk(self):
        """Free space where Docker keeps its data (Docker Desktop: its VM, so the
        workspace's disk is checked instead)."""
        where = self.docker_root if self.docker_root and Path(self.docker_root).exists() else str(self.workspace)
        free = self.disk_free_gb(where)
        if free is None:
            self.add(WARN, "disk: free space unknown")
            return
        what = f"disk: {free:.1f} GB free ({where})"
        hint = (f"free space (`docker builder prune -f` removes the build cache; `docker image prune -f`) or "
                f"grow the disk: runs need {MIN_DISK_GB} GB, the paper suite {REC_DISK_GB}+ GB")
        if free < MIN_DISK_GB:
            self.add(FAIL, what, hint)
        elif free < REC_DISK_GB:
            self.add(WARN, what, hint)
        else:
            self.add(PASS, what)

    def network_check(self, docker_ok):
        if not docker_ok:
            return
        code, out = self.run(["docker", "network", "ls", "--filter", f"name=^{self.network}$",
                              "--format", "{{.Name}}"])
        if code == 0 and self.network in out.split():
            self.add(PASS, f"docker network {self.network} exists")
        else:
            self.add(WARN, f"docker network {self.network} missing",
                     "created by the management plane: `macon stack up` (or `make up`) before the cluster")

    def workspace_check(self):
        ws = self.workspace
        if (ws / "compose.yaml").is_file():
            self.add(PASS, f"workspace {ws}")
            if not (ws / ".env").is_file():
                self.add(WARN, "no .env in the workspace", "defaults (change-me passwords) apply; `macon init` writes one")
        else:
            self.add(WARN, f"{ws} is not a workspace (no compose.yaml)", "`macon init <dir>` creates one")

    def wsl(self):
        if not self.is_wsl():
            return
        self.add(PASS, "WSL2 detected")
        if str(self.workspace).startswith("/mnt/"):
            self.add(WARN, f"workspace on the Windows drive ({self.workspace})",
                     "slow bind mounts: keep it in the Linux filesystem (e.g. ~/macon)")

    def check(self):
        self.python()
        docker_ok = self.docker()
        self.tool("k3d", ["k3d", "version"], "`macon tools install` (tested version, no sudo)", pinned="k3d")
        self.tool("kubectl", ["kubectl", "version", "--client"], "`macon tools install` (tested version, no sudo)",
                  pinned="kubectl")
        self.tool("curl", ["curl", "--version"], "sudo apt install curl (used by `macon verify`)", WARN)
        self.ports(docker_ok)
        self.memory()
        self.disk()
        self.network_check(docker_ok)
        self.workspace_check()
        self.wsl()
        fails = sum(1 for r in self.results if r[0] == FAIL)
        warns = sum(1 for r in self.results if r[0] == WARN)
        self.out(f"\n{fails} FAIL, {warns} WARN" + ("" if fails else ": ready"))
        return 1 if fails else 0


def main(workspace=None):
    return Doctor(workspace=workspace).check()
