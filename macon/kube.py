"""Thin kubectl wrapper. Every cluster change of the CLI goes through Kube.

KUBECONFIG defaults to the testbed's generated kubeconfig; an exported
KUBECONFIG wins (handy from a git worktree). The file is passed by path only,
its content is never read or printed.
"""
import json
import os
import subprocess
import time

import yaml

from macon import paths

DEFAULT_KUBECONFIG = paths.workspace() / "infra" / ".generated" / "kubeconfig-continuum.yaml"


def kubeconfig():
    return os.environ.get("KUBECONFIG") or str(DEFAULT_KUBECONFIG)


def _epoch(iso):
    """'2026-12-13T22:40:05Z' -> seconds since the epoch (UTC)."""
    from datetime import datetime, timezone
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def docs_of(texts):
    """Parse YAML documents (list of strings, each one or more docs) into dicts."""
    out = []
    for t in texts:
        out += [d for d in yaml.safe_load_all(t) if d]
    return out


def describe(doc):
    meta = doc.get("metadata", {})
    ns = meta.get("namespace")
    return f"{doc.get('kind')}/{meta.get('name')}" + (f" -n {ns}" if ns else "")


class Kube:
    def __init__(self, dry_run=False, log=print, kubeconfig=None):
        """kubeconfig: explicit path (wins over KUBECONFIG and the default)."""
        self.dry_run = dry_run
        self.log = log
        self.kubeconfig = kubeconfig

    def run(self, args, input=None, check=True, capture=True):
        cmd = ["kubectl", "--kubeconfig", self.kubeconfig or kubeconfig()] + list(args)
        p = subprocess.run(cmd, input=input, text=True, capture_output=capture)
        if check and p.returncode != 0:
            raise RuntimeError(f"kubectl {' '.join(args[:3])} failed: {(p.stderr or '').strip()}")
        return p

    def reachable(self):
        return self.run(["get", "nodes", "-o", "name"], check=False).returncode == 0

    def live_nodes(self):
        """{k3d node name: {"name", "tier", "parent", "profile"[, "cpus", "memory_mb"]}} of the workers.

        Labels from continuum/*; cpus / memory_mb from the container limits (docker
        inspect, read-only), left out when Docker cannot be asked.
        """
        items = json.loads(self.run(["get", "nodes", "-o", "json"]).stdout)["items"]
        out = {}
        for it in items:
            name = it["metadata"]["name"]
            if "-agent-" not in name:
                continue
            lab = it["metadata"].get("labels", {})
            out[name] = {"name": lab.get("continuum/name", "?"), "tier": lab.get("continuum/tier", "?"),
                         "parent": lab.get("continuum/parent", ""), "profile": lab.get("continuum/profile")}
        if out:
            p = subprocess.run(["docker", "inspect", "-f", "{{.Name}} {{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}"]
                               + sorted(out), capture_output=True, text=True)
            for line in (p.stdout or "").splitlines() if p.returncode == 0 else []:
                cname, nano, mem = line.lstrip("/").split()
                if cname in out and int(nano) > 0 and int(mem) > 0:
                    cpus = int(nano) / 1e9
                    out[cname]["cpus"] = int(cpus) if cpus.is_integer() else cpus
                    out[cname]["memory_mb"] = int(mem) // (1024 * 1024)
        return out

    def apply(self, docs):
        """kubectl apply -f - (documents as dicts). Dry run: client-side only."""
        if not docs:
            return
        for d in docs:
            self.log(f"    apply {describe(d)}")
        args = ["apply", "-f", "-"] + (["--dry-run=client"] if self.dry_run else [])
        self.run(args, input=yaml.safe_dump_all(docs, sort_keys=False))

    def delete(self, docs, wait=True):
        if not docs:
            return
        for d in docs:
            self.log(f"    delete {describe(d)}")
        if self.dry_run:
            return
        self.run(["delete", "-f", "-", "--ignore-not-found", f"--wait={'true' if wait else 'false'}"],
                 input=yaml.safe_dump_all(docs, sort_keys=False))

    def ensure_namespace(self, ns, labels=None):
        doc = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns, "labels": labels or {}}}
        self.apply([doc])

    def delete_namespace(self, ns):
        self.log(f"    delete Namespace/{ns}")
        if not self.dry_run:
            self.run(["delete", "namespace", ns, "--ignore-not-found", "--wait=true"])

    def rollout_restart(self, ns, deploy, timeout_s=300):
        if self.dry_run:
            self.log(f"    rollout restart deploy/{deploy} -n {ns}")
            return
        self.run(["-n", ns, "rollout", "restart", f"deploy/{deploy}"])
        self.rollout_status(ns, deploy, timeout_s)

    def rollout_status(self, ns, deploy, timeout_s=300):
        if not self.dry_run:
            self.run(["-n", ns, "rollout", "status", f"deploy/{deploy}", f"--timeout={timeout_s}s"])

    def job_state(self, ns, name):
        """'complete', 'failed', 'running' or 'missing'."""
        p = self.run(["-n", ns, "get", "job", name, "-o", "json"], check=False)
        if p.returncode != 0:
            return "missing"
        conds = json.loads(p.stdout).get("status", {}).get("conditions", [])
        for c in conds:
            if c.get("status") == "True" and c.get("type") in ("Complete", "SuccessCriteriaMet"):
                return "complete"
            if c.get("status") == "True" and c.get("type") in ("Failed", "FailureTarget"):
                return "failed"
        return "running"

    def job_started(self, ns, name):
        """Epoch when the Job's container started running (None: not started yet), and
        why it waits otherwise (e.g. 'ContainerCreating', 'Pending')."""
        p = self.run(["-n", ns, "get", "pods", "-l", f"job-name={name}", "-o", "json"], check=False)
        if p.returncode != 0:
            return None, "no pod yet"
        items = json.loads(p.stdout).get("items", [])
        if not items:
            return None, "no pod yet"
        st = items[-1].get("status", {})
        for cs in st.get("containerStatuses", []):
            state = cs.get("state", {})
            for k in ("running", "terminated"):
                if state.get(k, {}).get("startedAt"):
                    return _epoch(state[k]["startedAt"]), k
            if state.get("waiting"):
                return None, state["waiting"].get("reason", "waiting")
        return None, st.get("phase", "Pending")

    def wait_jobs(self, jobs, timeout_s, poll_s=10, expected_s=None, label="load"):
        """Wait until every (ns, name) Job is complete or failed. Returns {job: state}.

        expected_s: the planned length, shown as a bar timed from the moment the
        containers actually start (pulling an image or scheduling is shown as
        waiting); the timeout also counts from then. self.jobs_started: that moment
        (UTC ISO), for the manifest.
        """
        self.jobs_started = None
        if self.dry_run or not jobs:
            return {f"{ns}/{n}": "dry-run" for ns, n in jobs}
        from macon import progress
        bar = progress.Bar(label, expected_s) if expected_s else None
        t0 = time.monotonic()
        deadline = t0 + timeout_s
        started, why = None, "starting"
        try:
            while True:
                states = {f"{ns}/{n}": self.job_state(ns, n) for ns, n in jobs}
                if all(s != "running" for s in states.values()) or time.monotonic() > deadline:
                    return states
                if started is None:
                    starts = [self.job_started(ns, n) for ns, n in jobs]
                    if all(s is not None for s, _ in starts):
                        started = max(s for s, _ in starts)
                        self.jobs_started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started))
                        deadline = max(deadline, time.monotonic() + timeout_s)
                    else:
                        why = next(w for s, w in starts if s is None)
                next_poll = time.monotonic() + poll_s
                while time.monotonic() < next_poll:
                    if bar:
                        if started is None:
                            bar.waiting(f"{label} not running yet ({why}: image download or scheduling)",
                                        time.monotonic() - t0)
                        else:
                            bar.update(max(0.0, time.time() - started))
                    time.sleep(min(1.0, max(0.0, next_poll - time.monotonic())))
        finally:
            if bar:
                bar.close()

    def logs(self, ns, target):
        p = self.run(["-n", ns, "logs", target, "--all-containers", "--tail=-1"], check=False)
        return p.stdout if p.returncode == 0 else f"(no logs: {(p.stderr or '').strip()})\n"
