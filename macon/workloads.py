"""Apps layer of the testbed (the v0.3 QoS app + the MACON agent identity), in Python.

Replaces the Terraform of workloads/ with the same steps and the same files:

  image   docker build -t qos-app:dev apps/qos-app && k3d image import qos-app:dev -c <cluster>
  app     kubectl apply -f k8s/apps/qos-app.yaml; rollout restart + status deploy/qos-app -n apps
          (the tag does not change on rebuilds: the restart makes pods pick the new image)
  rbac    kubectl apply -f k8s/apps/macon-agent-rbac.yaml; scripts/agent-kubeconfig.sh writes
          workloads/.generated/kubeconfig-macon-agent.yaml (mounted by compose at /kube)

Like the Terraform triggers, a step runs again only when its inputs changed, and a
re-run cascades (image -> app -> rbac). The inputs are hashed into
workloads/.generated/apps-state.json; the admin kubeconfig is one of them, so a
recreated cluster (new kubeconfig, image lost) redeploys everything. `down`
deletes the two manifests, the agent kubeconfig and the state file.

  python3 -m macon.workloads up|down|status [--cluster continuum] [--force] [--dry-run]

The admin kubeconfig is passed by path and only hashed; the agent token never
goes through this module (agent-kubeconfig.sh writes it from kubectl's stdout).
"""
import argparse
import hashlib
import json
import shlex
import subprocess
import sys
from pathlib import Path

from macon import images, paths, proc

CLUSTER = "continuum"
APP_IMAGE = "qos-app:dev"
APP_DIR = paths.resource("apps", "qos-app")
APP_MANIFEST = paths.resource("k8s", "apps", "qos-app.yaml")
RBAC_MANIFEST = paths.resource("k8s", "apps", "macon-agent-rbac.yaml")
AGENT_SCRIPT = paths.resource("scripts", "agent-kubeconfig.sh")
GENERATED = paths.workspace() / "workloads" / ".generated"
AGENT_KUBECONFIG = GENERATED / "kubeconfig-macon-agent.yaml"
STATE = GENERATED / "apps-state.json"
APP_NS, APP_DEPLOY = "apps", "qos-app"
ROLLOUT_TIMEOUT = "180s"
STEPS = ("image", "app", "rbac")


def admin_kubeconfig(cluster=CLUSTER):
    """The admin kubeconfig infra/ writes for `cluster` (same path workloads/main.tf used)."""
    return paths.workspace() / "infra" / ".generated" / f"kubeconfig-{cluster}.yaml"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_sha(directory):
    """Hash of every file of the image build context (name + content), so any
    change (app.py, qoswindow.py, Dockerfile, requirements.txt) rebuilds."""
    h = hashlib.sha256()
    for p in sorted(Path(directory).rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(str(p.relative_to(directory)).encode() + b"\0" + sha256(p).encode() + b"\0")
    return h.hexdigest()


def run(cmd):
    """Default command runner: quiet unless `macon -v` (macon/proc.py), raises on failure."""
    proc.run(cmd)


class Workloads:
    def __init__(self, cluster=CLUSTER, kubeconfig=None, image=APP_IMAGE, dry_run=False,
                 runner=run, log=print, state_path=STATE, agent_kubeconfig=AGENT_KUBECONFIG):
        self.cluster = cluster
        self.kubeconfig = Path(kubeconfig) if kubeconfig else admin_kubeconfig(cluster)
        self.image = image
        self.dry_run = dry_run
        self.runner = runner
        self.log = log
        self.state_path = Path(state_path)
        self.agent_kubeconfig = Path(agent_kubeconfig)

    # --- commands -------------------------------------------------------------------
    def kubectl(self, *args):
        return ["kubectl", "--kubeconfig", str(self.kubeconfig), *args]

    def commands(self, step):
        if step == "image":
            # the local source of macon/images.py (this layer is emulator-only)
            return images.build_commands(self.image, str(APP_DIR), self.cluster)
        if step == "app":
            return [self.kubectl("apply", "-f", str(APP_MANIFEST)),
                    self.kubectl("-n", APP_NS, "rollout", "restart", f"deploy/{APP_DEPLOY}"),
                    self.kubectl("-n", APP_NS, "rollout", "status", f"deploy/{APP_DEPLOY}",
                                 f"--timeout={ROLLOUT_TIMEOUT}")]
        if step == "rbac":
            return [self.kubectl("apply", "-f", str(RBAC_MANIFEST)),
                    [str(AGENT_SCRIPT), str(self.kubeconfig), str(self.agent_kubeconfig)]]
        raise ValueError(step)

    def down_commands(self):
        """What terraform destroy ran, in its order (rbac, then app). Failures are ignored."""
        return [self.kubectl("delete", "-f", str(RBAC_MANIFEST), "--ignore-not-found"),
                self.kubectl("delete", "-f", str(APP_MANIFEST), "--ignore-not-found")]

    def _exec(self, cmd, check=True):
        self.log("+ " + shlex.join(cmd))
        if self.dry_run:
            return
        try:
            self.runner(cmd)
        except (subprocess.CalledProcessError, OSError):
            if check:
                raise
            self.log("  (failed, ignored)")

    # --- state ----------------------------------------------------------------------
    def inputs(self):
        """Per-step input hashes (the Terraform triggers)."""
        kube = sha256(self.kubeconfig)
        return {"image": {"context": tree_sha(APP_DIR), "image": self.image, "cluster": self.cluster,
                          "kubeconfig": kube},
                "app": {"manifest": sha256(APP_MANIFEST), "kubeconfig": kube},
                "rbac": {"manifest": sha256(RBAC_MANIFEST), "script": sha256(AGENT_SCRIPT),
                         "kubeconfig": kube, "agent_kubeconfig": str(self.agent_kubeconfig)}}

    def load_state(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def save_state(self, state):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=1, sort_keys=True)
            f.write("\n")
        tmp.replace(self.state_path)

    def plan(self, force=False):
        """Steps that must run: changed inputs, plus everything after a step that runs
        (image -> app -> rbac, as the Terraform triggers chained the resource ids).
        A missing agent kubeconfig also re-runs rbac."""
        current, state = self.inputs(), self.load_state()
        todo, cascade = [], force
        for step in STEPS:
            stale = state.get(step) != current[step]
            if step == "rbac" and not self.agent_kubeconfig.exists():
                stale = True
            if cascade or stale:
                todo.append(step)
                cascade = True
        return todo, current

    # --- verbs ----------------------------------------------------------------------
    def check_cluster(self):
        if not self.kubeconfig.is_file():
            raise SystemExit(f"No kubeconfig {self.kubeconfig}: run 'make cluster-up' first")

    def up(self, force=False):
        self.check_cluster()
        todo, current = self.plan(force)
        if not todo:
            self.log("apps: up to date (nothing changed)")
            return []
        state = self.load_state()
        for step in todo:
            self.log(f"--- {step}")
            for cmd in self.commands(step):
                self._exec(cmd)
            if not self.dry_run:
                state[step] = current[step]
                self.save_state(state)   # after every step: a failure re-runs only what is left
        return todo

    def down(self):
        """Delete the app and the agent identity (the cluster stays). Works without state
        and without a cluster: every deletion is best effort, as in terraform destroy."""
        if self.kubeconfig.is_file():
            for cmd in self.down_commands():
                self._exec(cmd, check=False)
        else:
            self.log(f"no kubeconfig {self.kubeconfig}: nothing to delete in the cluster")
        for path in (self.agent_kubeconfig, self.state_path):
            self.log(f"+ rm -f {path}")
            if not self.dry_run:
                path.unlink(missing_ok=True)

    def status(self):
        """Offline: which steps `up` would run and why (does not query the cluster)."""
        if not self.kubeconfig.is_file():
            self.log(f"no kubeconfig {self.kubeconfig}: cluster not created")
            return None
        todo, _ = self.plan()
        self.log(f"state: {self.state_path if self.state_path.exists() else 'none (never deployed)'}")
        self.log(f"agent kubeconfig: {self.agent_kubeconfig if self.agent_kubeconfig.exists() else 'missing'}")
        for step in STEPS:
            self.log(f"  {step:6s} {'would run' if step in todo else 'up to date'}")
        return todo


def main(argv=None):
    p = argparse.ArgumentParser(prog="python3 -m macon.workloads",
                                description="Deploy the QoS app and the MACON agent identity (apps layer)")
    p.add_argument("verb", choices=("up", "down", "status"))
    p.add_argument("--cluster", default=CLUSTER, help="k3d cluster name (default: continuum)")
    p.add_argument("--kubeconfig", help="admin kubeconfig (default: infra/.generated/kubeconfig-<cluster>.yaml)")
    p.add_argument("--image", default=APP_IMAGE, help="tag of the QoS app image (default: qos-app:dev)")
    p.add_argument("--force", action="store_true", help="up: run every step even if nothing changed")
    p.add_argument("--dry-run", action="store_true", help="print the commands, run nothing, write nothing")
    a = p.parse_args(argv)
    w = Workloads(cluster=a.cluster, kubeconfig=a.kubeconfig, image=a.image, dry_run=a.dry_run)
    try:
        if a.verb == "up":
            w.up(force=a.force)
        elif a.verb == "down":
            w.down()
        else:
            w.status()
    except subprocess.CalledProcessError as e:
        print(f"FAILED ({e.returncode}): {shlex.join(e.cmd)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
