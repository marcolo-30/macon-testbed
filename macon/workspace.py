"""`macon init` (create a workspace) and `macon stack up|down` (management plane + cluster).

A workspace is the directory a pip user works in (macon/paths.py): the
management plane (compose.yaml, .env, management/), scenarios/, results/ and the
generated kubeconfigs. In a git checkout the repo root is the workspace and the
Makefile keeps doing the same (`make up`, `make cluster-up`, ...).

init copies the templates shipped with the package and never overwrites: if any
file it would write exists, it writes nothing. compose.yaml is the repo's
without the services of the compose profiles `agent` / `mas` (the v0.4 agents in
compose; scenarios run the agents as pods), whose build context agent/ is not
part of a workspace. .env is .env.example with a fresh random secret in place of
every `change-me` (the file is mode 600; secrets are never printed).
"""
import os
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path

import yaml

import macon
from macon import paths, proc

PROJECT = "macon"
# Example scenarios copied into a new workspace (the rest stay in the package: shipped
# examples are found by `macon.paths.find` anyway).
SCENARIOS = ("example.yaml", "smoke.yaml", "selftest.yaml", "current-7.yaml", "byoa-hello.yaml", "hetero.yaml",
             "two-apps.yaml", "edge-fog-only.yaml", "uneven.yaml", "one-domain-two-fogs.yaml",
             "e2e-ubench.yaml")
GITIGNORE = ".env\nresults/*\n!results/.gitkeep\ninfra/.generated/\nworkloads/.generated/\n"
README = """# MACON testbed workspace

Created by `macon init` (macon-testbed {version}). Your files:

- `compose.yaml`, `.env`, `management/`: the management plane (ejabberd, OTel
  Collector, Prometheus, Grafana, Loki, Alloy). `.env` holds generated secrets:
  do not commit it.
- `scenarios/`: example scenarios and `templates/` (docs: docs/scenario.md of
  the repository).
- `results/`: one directory per run (`macon run`).
- `infra/.generated/`, `workloads/.generated/`: kubeconfigs written by macon.

First steps:

    macon doctor                              # prerequisites
    macon stack up                            # management plane + a k3d cluster (1 fog, 1 edge, 1 cloud)
    macon topology scenarios/example.yaml     # preview (applies nothing)
    macon up scenarios/example.yaml           # apps + agents
    macon run scenarios/example.yaml --allow-dirty
    macon stack down                          # cluster + management plane (keeps volumes)

Guide: https://github.com/marcolo-30/macon-testbed/tree/main/docs/guide
"""


class WorkspaceError(RuntimeError):
    pass


# --- init ------------------------------------------------------------------------------
def compose_text(src):
    """The workspace compose.yaml: the repo's without the services of a profile."""
    with open(src, encoding="utf-8") as f:
        doc = yaml.safe_load(f)
    doc = {k: v for k, v in doc.items() if not str(k).startswith("x-")}
    doc["services"] = {n: s for n, s in doc["services"].items() if not s.get("profiles")}
    used = set()
    for s in doc["services"].values():
        for v in s.get("volumes", []):
            if isinstance(v, str) and not v.startswith((".", "/")):
                used.add(v.split(":", 1)[0])
    if "volumes" in doc:
        doc["volumes"] = {k: v for k, v in doc["volumes"].items() if k in used}
    header = (f"# Management plane of a MACON workspace, written by `macon init` (macon-testbed {macon.__version__}).\n"
              "# Same services, images (pinned by digest) and volumes as the repository's compose.yaml,\n"
              "# without the compose-profile agents (scenarios run the agents as pods).\n")
    return header + yaml.safe_dump(doc, sort_keys=False, default_flow_style=False)


def env_text(src, token=lambda: secrets.token_urlsafe(18)):
    """.env.example with every `change-me` of an active line replaced by a new secret."""
    out = []
    with open(src, encoding="utf-8") as f:
        for line in f:
            if not line.lstrip().startswith("#") and "change-me" in line:
                def fresh(_):
                    s = token()
                    if not s or not re.fullmatch(r"[A-Za-z0-9_-]+", s):
                        raise WorkspaceError("could not generate a secret")
                    return s
                line = re.sub(r"change-me", fresh, line)
            out.append(line)
    return "".join(out)


def _ignore(directory, names):
    return shutil.ignore_patterns(*paths.EXCLUDE)(directory, names)


def plan_init(dest):
    """[(relative path, kind, source)] that init writes: kind file | text | tree | dir."""
    res = paths.resource
    items = [("compose.yaml", "text", lambda: compose_text(res("compose.yaml"))),
             (".env", "secret", lambda: env_text(res(".env.example"))),
             (".env.example", "file", res(".env.example")),
             ("management", "tree", res("management")),
             ("scenarios/templates", "tree", res("scenarios", "templates"))]
    items += [(f"scenarios/{s}", "file", res("scenarios", s)) for s in SCENARIOS
              if res("scenarios", s).is_file()]
    items += [("results/.gitkeep", "text", lambda: ""),
              (".gitignore", "text", lambda: GITIGNORE),
              ("README.md", "text", lambda: README.format(version=macon.__version__))]
    return items


def init(dest, log=print):
    """Create a workspace in `dest` (created if missing). Refuses to overwrite anything."""
    dest = Path(dest).expanduser().resolve()
    if dest.exists() and not dest.is_dir():
        raise WorkspaceError(f"{dest} exists and is not a directory")
    items = plan_init(dest)
    clash = [rel for rel, _, _ in items if (dest / rel).exists()]
    if clash:
        raise WorkspaceError(f"{dest}: would overwrite {', '.join(clash)}; nothing written "
                             "(use an empty directory)")
    for rel, kind, src in items:              # sources first: fail before writing anything
        if kind in ("file", "tree") and not Path(src).exists():
            raise WorkspaceError(f"resource {src} missing from the package; nothing written")
    texts = {rel: src() for rel, kind, src in items if kind in ("text", "secret")}
    dest.mkdir(parents=True, exist_ok=True)
    for rel, kind, src in items:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if kind == "tree":
            shutil.copytree(src, target, ignore=_ignore)
        elif kind == "file":
            shutil.copy2(src, target)
        elif kind == "secret":
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(texts[rel])
        else:
            target.write_text(texts[rel], encoding="utf-8")
    log(f"workspace created in {dest}")
    for rel, _, _ in items:
        if "/" not in rel or rel.startswith("scenarios/templates"):
            log(f"  {rel}{'/' if (dest / rel).is_dir() else ''}" + ("  (generated secrets, mode 600)" if rel == ".env" else ""))
    log(f"  scenarios/ ({len([i for i in items if i[0].startswith('scenarios/') and i[1] == 'file'])} examples)")
    log(f"next: cd {dest} && macon doctor && macon stack up")
    return dest


# --- stack -----------------------------------------------------------------------------
def read_env(path):
    """KEY=value lines of a .env file (no shell expansion)."""
    env = {}
    if Path(path).is_file():
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


class Stack:
    """Management plane (docker compose in the workspace) + the cluster (macon.infra)."""

    def __init__(self, workspace=None, run=subprocess.run, log=print, sleep=time.sleep):
        self.ws = Path(workspace) if workspace is not None else paths.workspace()
        self.run, self.log, self.sleep = run, log, sleep

    def compose(self, *args, check=True, capture=False):
        if not (self.ws / "compose.yaml").is_file():
            raise WorkspaceError(f"{self.ws}: no compose.yaml; create a workspace with `macon init <dir>` "
                                 "and run macon there (or set MACON_HOME)")
        cmd = ["docker", "compose", *args]
        kw = {"cwd": self.ws, "text": True}
        quiet = not capture and not proc.verbose()      # `macon -v` streams compose's output
        if capture:
            kw.update(capture_output=True)
        elif quiet:
            kw.update(stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if quiet:
            from macon import progress
            with progress.activity(*progress.describe(cmd)):
                p = self.run(cmd, **kw)
        else:
            p = self.run(cmd, **kw)
        if check and p.returncode != 0:
            if quiet:
                proc.show_tail(cmd, p.returncode, getattr(p, "stdout", ""))
            raise WorkspaceError(f"docker compose {args[0]} failed (exit {p.returncode})")
        return p

    def bootstrap(self, tries=60):
        """XMPP accounts of .env (admin + XMPP_AGENTS), as scripts/bootstrap.sh does.
        Passwords are passed to ejabberdctl and never printed."""
        env = read_env(self.ws / ".env")
        domain = env.get("XMPP_DOMAIN", "macon.local")
        for _ in range(tries):
            if self.compose("exec", "-T", "ejabberd", "ejabberdctl", "status", check=False, capture=True).returncode == 0:
                break
            self.sleep(2)
        else:
            raise WorkspaceError("ejabberd did not become ready")
        accounts = [(env.get("XMPP_ADMIN_USER", "admin"), env.get("XMPP_ADMIN_PASS", "change-me"))]
        accounts += [tuple(p.split(":", 1)) for p in env.get("XMPP_AGENTS", "").split() if ":" in p]
        for user, password in accounts:
            p = self.compose("exec", "-T", "ejabberd", "ejabberdctl", "register", user, domain, password,
                             check=False, capture=True)
            out = (p.stdout or "") + (p.stderr or "")
            if p.returncode != 0 and "already registered" not in out:
                raise WorkspaceError(f"ejabberdctl could not register {user}@{domain} (exit {p.returncode})")
        self.log(f"XMPP accounts ready in {domain}: {', '.join(u for u, _ in accounts)}")

    def up(self, scenario=None, yes=False, cluster=True):
        self.log(f"--- management plane (docker compose, project {PROJECT}, in {self.ws})")
        (self.ws / "results").mkdir(exist_ok=True)
        self.compose("up", "-d")
        self.bootstrap()
        if cluster and scenario is not None:
            from macon import infra
            self.log("--- plane under test")
            self.log(f"kubeconfig: {infra.of(scenario).up(scenario, yes=yes, log=self.log)}")

    def down(self, scenario=None, cluster=True):
        """Cluster, then the management plane; the volumes (metrics, XMPP accounts) stay."""
        if cluster and scenario is not None:
            from macon import infra
            self.log("--- plane under test")
            infra.of(scenario).down(scenario, log=self.log)
        self.log("--- management plane")
        # the profiles also stop the compose agents of a checkout (`make agent`, `make mas-up`)
        self.compose("--profile", "agent", "--profile", "mas", "down")
