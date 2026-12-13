"""macon selftest: is this machine ready for experiments, and does one run work end to end?

    macon selftest                  # every check + one smoke run (about 15 min)
    macon selftest --quick          # checks only (about 1 min)
    macon selftest --clean          # also fix what it can: bring the cluster to the scenario and
                                    # remove leftovers (asks first; --yes: no questions)

Phases, each line PASS / WARN / FAIL (exit code 1 when anything FAILs). Each check
comes from a failure seen while running the experiments:

1. prerequisites   `macon doctor`: python, docker, compose, k3d, kubectl, ports, RAM, WSL
2. repository      uncommitted changes (`macon run` refuses them)
3. management      Prometheus, ejabberd and the OTel Collector answer
4. cluster         the cluster exists and matches the scenario: nodes Ready, limits,
                   netem rules (lost when Docker or the host restarts); --clean applies
                   the differences (`macon up --yes`)
5. leftovers       apps and agents of other scenarios, load jobs still running,
                   crashing pods (macon/leftovers.py); --clean removes them
6. node memory     no node close to its memory ceiling before the run
7. agent image     the agent's unit tests inside the agent image (catches library
                   upgrades that break the agent, e.g. SPADE 4.3); only in a checkout
8. smoke run       scenarios/selftest.yaml: `macon up` + one reactive run + report;
                   checks status ok, no stall, every agent alive with events, at least
                   one migration, the report written; then removes its apps and agents

The smoke run starts only when nothing FAILed before it. Without --clean the
self-test changes nothing before the smoke run: each FAIL says what to run.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

from macon import doctor, infra, leftovers, paths, runner
from macon.scenario import load

PASS, WARN, FAIL = doctor.PASS, doctor.WARN, doctor.FAIL
MEM_WARN = 0.90                    # node memory used / ceiling
SCENARIO = "selftest.yaml"


def default_scenario():
    for d in (paths.workspace() / "scenarios", paths.resource("scenarios")):
        if (d / SCENARIO).exists():
            return d / SCENARIO
    raise RuntimeError(f"scenarios/{SCENARIO} not found")


def tcp_open(host, port, timeout=3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def http_ok(url, timeout=5):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= r.status < 300
    except OSError:
        return False


def node_memory(cluster, run=subprocess.run):
    """{container: (used MiB, limit MiB)} of the cluster's node containers (docker stats)."""
    p = run(["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}"],
            capture_output=True, text=True)
    out = {}
    if p.returncode != 0:
        return out
    for line in p.stdout.splitlines():
        name, _, usage = line.partition("\t")
        if not name.startswith(f"k3d-{cluster}-agent-"):
            continue
        try:
            used, limit = (_mib(x.strip()) for x in usage.split("/"))
        except ValueError:
            continue
        out[name] = (used, limit)
    return out


def _mib(text):
    units = {"B": 1 / 2**20, "KiB": 1 / 1024, "kB": 1 / 1024, "MiB": 1, "MB": 1, "GiB": 1024, "GB": 1024}
    for u in sorted(units, key=len, reverse=True):
        if text.endswith(u):
            return float(text[:-len(u)]) * units[u]
    raise ValueError(text)


def check_run(manifest, outdir, agent_arm):
    """Problems of one smoke run from its manifest and result directory ([] = fine)."""
    problems = []
    if manifest.get("status") != "ok":
        problems.append(f"status {manifest.get('status')}")
    problems += manifest.get("agent_problems") or []
    health = manifest.get("health") or {}
    if health.get("ok") is False:
        problems.append(f"the testbed stalled {health.get('stall_s')} s during the load (host sleep?)")
    if not agent_arm:
        return problems
    agents = sorted(p.parent.name for p in Path(outdir).glob("agent-*/events.jsonl"))
    if not agents:
        problems.append("no agent events collected")
    migrations = 0
    for name in agents:
        kinds = [json.loads(line).get("kind") for line in
                 (Path(outdir) / name / "events.jsonl").read_text().splitlines() if line.strip()]
        if "agent_started" not in kinds:
            problems.append(f"{name}: no agent_started event")
        migrations += kinds.count("migration_done")
    if agents and migrations == 0:
        problems.append("no migration: the load did not trigger the agents")
    return problems


class SelfTest:
    def __init__(self, scenario, kube, quick=False, clean=False, yes=False, keep=False,
                 out=print, ask=input):
        self.sc, self.kube = scenario, kube
        self.quick, self.clean, self.yes, self.keep = quick, clean, yes, keep
        self.out, self.ask = out, ask
        self.results = []

    def add(self, status, what, hint=""):
        self.results.append((status, what, hint))
        self.out(f"{status}  {what}" + (f"  -> {hint}" if hint else ""))

    def failed(self):
        return any(r[0] == FAIL for r in self.results)

    def confirm(self, question):
        if self.yes:
            return True
        return self.ask(f"{question} [y/N] ").strip().lower() in ("y", "yes", "s", "si", "sí")

    PHASES = 8

    def phase(self, title):
        """"3. management plane" -> "== [3/8] management plane" (where the self-test is)."""
        num, _, rest = title.partition(". ")
        self.out(f"\n== [{num}/{self.PHASES}] {rest}" if num.isdigit() else f"\n== {title}")

    # --- phases ------------------------------------------------------------------
    def prerequisites(self):
        self.phase("1. prerequisites (macon doctor)")
        d = doctor.Doctor(out=lambda *_: None)
        d.check()
        for status, what, hint in d.results:
            self.add(status, what, hint)

    def repository(self):
        self.phase("2. repository")
        if paths.checkout() is None:
            self.add(PASS, "installed package (no git checkout)")
            return
        if runner._git()["dirty"]:
            self.add(WARN, "uncommitted changes", "`macon run` refuses them; the smoke run uses --allow-dirty "
                                                    "and its manifest records it")
        else:
            self.add(PASS, "git tree clean")

    def management(self):
        self.phase("3. management plane")
        prom = (self.sc.get("infra") or {}).get("prometheus_url") or "http://localhost:9090"
        if http_ok(prom.rstrip("/") + "/-/ready"):
            self.add(PASS, f"Prometheus ready ({prom})")
        else:
            self.add(FAIL, f"Prometheus not ready ({prom})", "`macon stack up` (or `make up`)")
        for port, what in ((5222, "ejabberd (XMPP)"), (4317, "OTel Collector (OTLP)")):
            if tcp_open("localhost", port):
                self.add(PASS, f"{what} on port {port}")
            else:
                self.add(FAIL, f"{what}: nothing on port {port}", "`macon stack up` (or `make up`)")

    def cluster(self):
        self.phase("4. cluster")
        if not self.kube.reachable():
            self.add(FAIL, "cluster not reachable", f"`macon up {self.sc['path']} --yes`")
            return False
        be = infra.of(self.sc)
        changes = be.plan(self.sc, log=lambda *_: None)
        if changes and self.clean and self.confirm(
                f"the cluster differs from {self.sc['name']} in {len(changes)} point(s) (node limits, labels, "
                "netem...); bring it to the scenario now?"):
            for c in changes:
                self.out(f"    {c}")
            be.up(self.sc, yes=True, log=self.out)
            changes = be.plan(self.sc, log=lambda *_: None)
            if not changes:
                self.add(PASS, "cluster brought to the scenario")
        netem = [c for c in changes if "netem" in c]
        other = [c for c in changes if "netem" not in c]
        if other:
            self.add(FAIL, "the cluster differs from the scenario: " + "; ".join(other[:3])
                     + (" ..." if len(other) > 3 else ""), f"`macon up {self.sc['path']} --yes`")
        if netem and not other:          # with other changes, `macon up --yes` re-applies netem too
            self.add(FAIL, f"netem rules missing or different on {len(netem)} node(s)",
                     f"`macon infra netem {self.sc['path']}` (lost after a Docker / host restart)")
        if not changes:
            self.add(PASS, "the live cluster matches the scenario (nodes, limits, netem)")
        p = self.kube.run(["get", "nodes", "-o", "json"], check=False)
        notready = []
        for n in json.loads(p.stdout).get("items", []) if p.returncode == 0 else []:
            ready = [c for c in n["status"].get("conditions", []) if c["type"] == "Ready"]
            if not ready or ready[0]["status"] != "True":
                notready.append(n["metadata"]["name"])
        if notready:
            self.add(FAIL, f"nodes not Ready: {', '.join(notready)}", "`kubectl describe node <name>`")
        else:
            self.add(PASS, "every node Ready")
        return True

    def leftover_check(self):
        self.phase("5. leftovers of earlier runs / other scenarios")
        items = leftovers.find(self.sc, self.kube)
        removable = [i for i in items if i["removable"]]
        # a locally built image missing on a node (deleted by the kubelet on a full disk): fixable
        never = [i for i in items if not i["removable"] and i.get("reason") == "ErrImageNeverPull"]
        repaired = []
        if never and self.clean and self.confirm(f"import the missing image(s) again and recreate "
                                                 f"{len(never)} pod(s)?"):
            repaired = leftovers.repair_never_pull(never, self.sc, self.kube, log=self.out)
        for it in items:
            if it in repaired:
                self.add(WARN, leftovers.describe(it), "image imported again and pod recreated; if it happens "
                                                       "again the disk is nearly full (`macon doctor`)")
            elif it in never:
                self.add(FAIL, leftovers.describe(it), "`macon selftest --clean` imports the image again")
            elif not it["removable"]:
                self.add(FAIL, leftovers.describe(it), "fix the cause (`kubectl describe pod`); not removed")
        if not removable:
            if not items:
                self.add(PASS, "no leftovers")
            return
        for it in removable:
            self.add(WARN if self.clean else FAIL, leftovers.describe(it),
                     "" if self.clean else "`macon selftest --clean` removes it")
        if not self.clean:
            return
        if not self.confirm(f"remove these {len(removable)} leftover(s)?"):
            self.add(FAIL, "leftovers kept (answered no)")
            return
        leftovers.remove(removable, self.kube, log=self.out)
        rest = [i for i in leftovers.find(self.sc, self.kube) if i["removable"]]
        if rest:
            self.add(FAIL, f"{len(rest)} leftover(s) still there after removing them")
        else:
            self.add(PASS, f"removed {len(removable)} leftover(s)")

    def memory(self):
        self.phase("6. node memory")
        cluster = (self.sc.get("infra") or {}).get("cluster") or "continuum"
        mem = node_memory(cluster)
        if not mem:
            self.add(WARN, "node memory unknown (docker stats)")
            return
        full = {c: u for c, u in mem.items() if u[1] and u[0] / u[1] >= MEM_WARN}
        for c, (used, limit) in sorted(full.items()):
            self.add(WARN, f"{c}: {used:.0f} of {limit:.0f} MiB used",
                     "a node this full makes new pods fail their readiness: check step 5, then "
                     "`kubectl get pods -A -o wide`")
        if not full:
            worst = max(mem.items(), key=lambda kv: kv[1][0] / kv[1][1] if kv[1][1] else 0)
            self.add(PASS, f"every node below {MEM_WARN:.0%} of its memory ceiling "
                           f"(fullest {worst[0]}: {worst[1][0]:.0f} of {worst[1][1]:.0f} MiB)")

    def agent_image(self):
        self.phase("7. agent image")
        tests = paths.resource("agent", "tests")      # they read ml/ and infra/ too: mount the root
        if not tests.is_dir():
            self.add(PASS, "agent tests not shipped with the package: skipped (run in a git checkout)")
            return
        from macon import images
        image = images.ref("agent", self.sc)
        cmd = ["docker", "run", "--rm", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
               "-v", f"{paths.resource_root()}:/repo:ro", "-w", "/repo/agent", "--entrypoint", "python",
               image, "-m", "unittest", "discover", "-s", "tests"]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        last = (p.stderr.strip().splitlines() or ["?"])[-1]
        if p.returncode == 0:
            self.add(PASS, f"agent unit tests in {image}: {last}")
        else:
            self.add(FAIL, f"agent unit tests fail in {image}: {last}",
                     "the agent's dependencies changed (rebuild the image, or fix the agent)")

    def smoke(self):
        self.phase("8. smoke run")
        if self.quick:
            self.add(PASS, "skipped (--quick)")
            return
        if self.failed():
            self.add(FAIL, "not started: fix the FAILs above first")
            return
        name, res = self.sc["name"], runner.results_dir()
        stale = [Path(res) / runner.run_id(self.sc, a, s) for a in self.sc["arms"] for s in self.sc["seeds"]]
        stale.append(Path(res) / f"{name}-report")
        for d in stale:
            if d.exists():
                self.out(f"    remove the previous self-test results {d}")
                shutil.rmtree(d)
        try:
            runner.up(self.sc, yes=False, log=self.out)
            manifests = runner.run(self.sc, allow_dirty=True, log=self.out)
        except (RuntimeError, subprocess.CalledProcessError) as e:
            self.add(FAIL, f"the smoke run aborted: {e}")
            return
        finally:
            if not self.keep:
                self.out("--- remove the self-test apps and agents")
                try:
                    runner.down(self.sc, log=self.out)
                except (RuntimeError, subprocess.CalledProcessError) as e:
                    self.add(WARN, f"could not remove the self-test apps: {e}", f"`macon down {self.sc['path']}`")
        for m in manifests:
            outdir = Path(res) / m["run_id"]
            problems = check_run(m, outdir, m["arm"] not in ("none", "cloud"))
            if problems:
                self.add(FAIL, f"{m['run_id']}: " + "; ".join(problems), f"see {outdir}")
            else:
                self.add(PASS, f"{m['run_id']}: ok, no stall, agents alive, migrated")
        from macon import report
        try:
            report.main([str(self.sc["path"])])
        except (RuntimeError, OSError, ValueError, SystemExit) as e:
            self.add(FAIL, f"report failed: {e}")
            return
        summary = Path(res) / f"{name}-report" / "summary.md"
        if summary.exists():
            self.add(PASS, f"report written ({summary})")
        else:
            self.add(FAIL, f"no report ({summary} missing)")

    def check(self):
        self.prerequisites()
        self.repository()
        self.management()
        if self.cluster():
            self.leftover_check()
            self.memory()
        self.agent_image()
        self.smoke()
        fails = sum(1 for r in self.results if r[0] == FAIL)
        warns = sum(1 for r in self.results if r[0] == WARN)
        self.out(f"\n{fails} FAIL, {warns} WARN" + ("" if fails else ": the testbed works"))
        return 1 if fails else 0


def main(scenario_path=None, quick=False, clean=False, yes=False, keep=False):
    sc = load(scenario_path or default_scenario())
    kube = runner._kube(sc, False, print)
    return SelfTest(sc, kube, quick=quick, clean=clean, yes=yes, keep=keep).check()


if __name__ == "__main__":
    sys.exit(main())
