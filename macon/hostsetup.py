"""`macon setup`: check this machine and install what the testbed is missing.

    macon setup            # shows what it would install, asks, installs, then `macon doctor`
    macon setup --yes      # no question (scripts/install.sh uses it)
    macon setup --dry-run  # only the plan

What it can install:
- Docker Engine + compose v2 (apt: docker.io docker-compose-v2; when those
  packages do not exist, Docker's get.docker.com script), started as a service;
- compose v2 alone, when Docker is there without it;
- your user in the `docker` group (takes effect after logging out and in);
- curl (apt);
- k3d, kubectl and docker buildx, the tested versions, without sudo
  (`macon tools install`, macon/tools.lock.yaml).
System packages need sudo: it asks for your password once (sudo -v), before
anything runs. In WSL it does not install Docker: Docker Desktop provides it.
What it cannot fix (memory, ports in use, Python) stays in `macon doctor`.
"""
import grp
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import urllib.request

from macon import doctor, proc, tools

APT_DOCKER = ["docker.io", "docker-compose-v2"]
APT_COMPOSE = (["docker-compose-v2"], ["docker-compose-plugin"])
GET_DOCKER = "https://get.docker.com"


class Action:
    def __init__(self, what, fn, sudo=False):
        self.what, self.fn, self.sudo = what, fn, sudo


class Setup:
    def __init__(self, run=doctor.run, which=shutil.which, is_wsl=doctor.is_wsl, uid=os.geteuid,
                 user=None, groups=None, out=print, ask=input, interactive=None, proc_run=proc.run,
                 tools_status=None, tools_install=None, fetch=None):
        self.run, self.which, self.is_wsl, self.uid = run, which, is_wsl, uid
        self.user = user or pwd.getpwuid(os.getuid()).pw_name
        self.groups = groups or _docker_group_members
        self.out, self.ask = out, ask
        self.interactive = sys.stdin.isatty() if interactive is None else interactive
        self.proc_run = proc_run
        self.tools_status = tools_status or (lambda: tools.status(log=lambda *_: None))
        self.tools_install = tools_install or (lambda names: tools.install(names, log=self.out))
        self.fetch = fetch or _fetch
        self.relogin = False
        self.notes = []

    # --- probes (read-only) --------------------------------------------------------
    def docker_state(self):
        """'missing' | 'ok' | 'denied' (no permission on the socket) | 'down'."""
        if not self.which("docker"):
            return "missing"
        code, out = self.run(["docker", "info", "--format", "{{.ServerVersion}}"])
        if code == 0:
            return "ok"
        return "denied" if "permission denied" in out.lower() else "down"

    def compose_ok(self):
        return self.run(["docker", "compose", "version", "--short"])[0] == 0

    def sudo(self):
        return [] if self.uid() == 0 else ["sudo"]

    # --- plan --------------------------------------------------------------------------
    def plan(self):
        acts = []
        apt = bool(self.which("apt-get"))
        can_sudo = self.uid() == 0 or bool(self.which("sudo"))
        system = apt and can_sudo
        state = self.docker_state()
        if state == "missing":
            if self.is_wsl():
                self.notes.append("docker not found: in WSL, install Docker Desktop and enable its WSL integration "
                                  "for this distro (README, Windows), then run `macon setup` again")
            elif not system:
                self.notes.append("docker not found and no apt/sudo here: install Docker Engine "
                                  "(https://docs.docker.com/engine/install/), then run `macon setup` again")
            else:
                acts.append(Action("Docker Engine + compose v2 (apt: " + " ".join(APT_DOCKER) + ")",
                                   self.install_docker, sudo=True))
                acts.append(Action(f"add {self.user} to the docker group", self.add_group, sudo=True))
        else:
            if not self.compose_ok():
                if system:
                    acts.append(Action("docker compose v2 (apt)", self.install_compose, sudo=True))
                else:
                    self.notes.append("docker compose v2 missing: install the docker-compose-plugin package")
            if state == "down":
                if self.is_wsl():
                    self.notes.append("docker daemon not reachable: start Docker Desktop")
                elif can_sudo:
                    acts.append(Action("start the docker service", self.start_docker, sudo=True))
            if state == "denied":
                if self.user in self.groups():
                    self.relogin = True
                    self.notes.append(f"{self.user} is in the docker group, but this session started before: "
                                      "log out and in (or `newgrp docker`)")
                elif can_sudo:
                    acts.append(Action(f"add {self.user} to the docker group", self.add_group, sudo=True))
        if not self.which("curl"):
            if system:
                acts.append(Action("curl (apt)", lambda: self.apt(["curl"]), sudo=True))
        off = self.tools_status()
        if off:
            acts.append(Action("tested " + ", ".join(off) + " (`macon tools install`, no sudo)",
                               lambda: self.tools_install(off)))
        return acts

    # --- actions ---------------------------------------------------------------------
    def apt(self, packages, update=True):
        env = ["env", "DEBIAN_FRONTEND=noninteractive"]
        if update:
            self.proc_run(self.sudo() + env + ["apt-get", "update", "-qq"])
        self.proc_run(self.sudo() + env + ["apt-get", "install", "-y", "-qq", *packages])

    def install_docker(self):
        try:
            self.apt(APT_DOCKER)
        except subprocess.CalledProcessError:
            self.out(f"    the distribution's Docker packages are not available: Docker's script ({GET_DOCKER})")
            fd, path = tempfile.mkstemp(suffix="-get-docker.sh")
            try:
                with os.fdopen(fd, "wb") as f:
                    self.fetch(GET_DOCKER, f)
                self.proc_run(self.sudo() + ["sh", path])
            finally:
                os.unlink(path)
        self.start_docker()

    def install_compose(self):
        last = None
        for i, pkgs in enumerate(APT_COMPOSE):
            try:
                return self.apt(pkgs, update=(i == 0))
            except subprocess.CalledProcessError as e:
                last = e
        raise last

    def start_docker(self):
        p = self.proc_run(self.sudo() + ["systemctl", "enable", "--now", "docker"], check=False)
        if p.returncode != 0:
            self.proc_run(self.sudo() + ["service", "docker", "start"])

    def add_group(self):
        self.proc_run(self.sudo() + ["groupadd", "-f", "docker"])
        self.proc_run(self.sudo() + ["usermod", "-aG", "docker", self.user])
        self.relogin = True

    # --- main ------------------------------------------------------------------------
    def main(self, yes=False, dry_run=False):
        self.out("checking this machine (macon setup) ...")
        acts = self.plan()
        for n in self.notes:
            self.out(f"  note: {n}")
        if not acts:
            self.out("nothing to install")
        else:
            self.out("to install:")
            for a in acts:
                self.out(f"  - {a.what}" + ("  [sudo]" if a.sudo and self.uid() != 0 else ""))
            if dry_run:
                return 0
            if not yes:
                if not self.interactive:
                    self.out("not a terminal: run `macon setup --yes` to install")
                    return 1
                if self.ask("install now? [Y/n] ").strip().lower() not in ("", "y", "yes", "s", "si", "sí"):
                    self.out("nothing installed")
                    return 1
            if any(a.sudo for a in acts) and self.uid() != 0:
                self.out("sudo may ask for your password:")
                subprocess.run(["sudo", "-v"], check=True)        # the prompt, before any spinner
            for i, a in enumerate(acts, 1):
                self.out(f"[{i}/{len(acts)}] {a.what}")
                a.fn()
        if dry_run:
            return 0
        if self.relogin:
            self.out("\nIMPORTANT: log out and in again (or run `newgrp docker`) so docker works without sudo;\n"
                     "then run `macon doctor` (it should end with `0 FAIL`).")
            return 0
        self.out("\nchecking again (macon doctor):")
        tools.add_to_path()
        return doctor.main()


def _docker_group_members():
    try:
        return list(grp.getgrnam("docker").gr_mem)
    except KeyError:
        return []


def _fetch(url, out):
    with urllib.request.urlopen(url, timeout=60) as r:
        shutil.copyfileobj(r, out)


def main(yes=False, dry_run=False):
    return Setup().main(yes=yes, dry_run=dry_run)
