"""Pipeline behind `macon up`, `macon down` and `macon run`.

cluster (only if the topology differs, and only with --yes) -> apps -> agents.
Apps and agents come from plug-ins (macon/plugins.py); missing ones are skipped.
"""
import inspect
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

import yaml

import macon
from macon import health, infra, leftovers, plugins, progress, topology
from macon import kube as kube_mod
from macon.kube import Kube, docs_of
from macon import paths

AGENTS_NS = "macon-agents"


def _now():
    t = time.time()
    return {"utc": datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "epoch": round(t, 3)}


def results_dir():
    return os.environ.get("MACON_RESULTS_DIR") or str(paths.workspace() / "results")


def run_id(scenario, arm, seed):
    return f"{scenario['name']}-{arm}-s{seed}"


# --- cluster -----------------------------------------------------------------

def cluster_command(scenario):
    """(argv, extra env) of the equivalent `make cluster-up` call (counts; extra env for the
    legacy Terraform inputs). Informational: the cluster step calls the infra backend."""
    mv, _ = topology.make_vars(scenario)
    return ["make", "cluster-up"] + [f"{k}={v}" for k, v in mv.items()], topology.extra_env(scenario)


def cluster_step(scenario, kube, yes=False, log=print):
    """Leave the cluster alone if it matches the scenario; otherwise create / update it with --yes.

    The infra backend of the scenario (macon/infra/) decides: its plan() lists
    the changes (node set, labels, limits, netem, measurement layer), up() applies them.
    """
    log("--- cluster")
    be = infra.of(scenario)
    changes = be.plan(scenario, log=log)
    if not changes:
        log("    the live cluster matches the scenario: no change")
        return False
    log(f"    the cluster differs from the scenario (backend {scenario.get('infra', {}).get('backend', 'k3d')}):")
    for c in changes:
        log(f"      {c}")
    if not yes:
        raise RuntimeError("cluster change needed: re-run with --yes to apply it (or `macon plan` to preview)")
    if kube.dry_run:
        log("    (dry run: not applied)")
        return True
    be.up(scenario, yes=True, log=log)
    return True


# --- apps --------------------------------------------------------------------

def _build(mod, scenario):
    """mod.build(scenario=...) when the plug-in takes it (macon/images.py decides local
    build + import or registry), else the older mod.build()."""
    try:
        params = inspect.signature(mod.build).parameters
    except (TypeError, ValueError):
        params = {}
    return mod.build(scenario=scenario) if "scenario" in params else mod.build()


def _deployments(docs):
    return [(d["metadata"].get("namespace"), d["metadata"]["name"]) for d in docs if d.get("kind") == "Deployment"]


def app_labels(app, scenario):
    return {"macon/scenario": scenario["name"], "macon/app": app["name"], "macon/domain": app["domain"]}


def app_docs(app, scenario, log=print):
    """The app's objects; its Namespace carries the macon/* labels (macon/leftovers.py
    tells the apps of other scenarios by them, so every apply must keep them)."""
    mod = plugins.app_module(app["type"], log)
    docs = docs_of(mod.render(app, scenario)) if mod else []
    for d in docs:
        if d.get("kind") == "Namespace":
            d["metadata"].setdefault("labels", {}).update(app_labels(app, scenario))
    return mod, docs


def apps_up(scenario, kube, build=False, log=print):
    log("--- apps")
    if not scenario["apps"]:
        log("    no apps in the scenario")
    for app in scenario["apps"]:
        log(f"  {app['name']} ({app['type']}) -> namespace {app['namespace']}, domain {app['domain']}")
        mod, docs = app_docs(app, scenario, log)
        if mod is None:
            continue
        if build and (hasattr(mod, "build_app") or hasattr(mod, "build")):
            log("    build")
            if not kube.dry_run:
                # build_app(app, scenario): plug-ins whose images depend on the app (container)
                mod.build_app(app, scenario) if hasattr(mod, "build_app") else _build(mod, scenario)
        kube.ensure_namespace(app["namespace"], app_labels(app, scenario))
        kube.apply(docs)
        for ns, name in _deployments(docs):
            kube.rollout_status(ns or app["namespace"], name)


def apps_reset(scenario, kube, run, log=print):
    """Known state before a run: manifests re-applied (undoes migrations), fresh pods."""
    log("--- reset apps")
    for app in scenario["apps"]:
        mod, docs = app_docs(app, scenario, log)
        if mod is None:
            continue
        if hasattr(mod, "reset"):
            mod.reset(app, scenario, run)
            continue
        kube.apply(docs)
        for ns, name in _deployments(docs):
            kube.rollout_restart(ns or app["namespace"], name)


def apps_down(scenario, kube, log=print):
    log("--- apps")
    for app in scenario["apps"]:
        kube.delete_namespace(app["namespace"])


# --- agents ------------------------------------------------------------------

def agent_docs(scenario, arm, run, log=print):
    if arm in ("none", "cloud"):
        return []
    mod = plugins.agents_module(log)
    if mod is None:
        return []
    # Only to find the objects to delete: no account registration, dummy passwords.
    try:
        users = [a["user"] for a in mod.plan(scenario)]
        return docs_of(mod.render(scenario, arm, run, passwords={u: "unused" for u in users},
                                  register=False))
    except (AttributeError, TypeError):
        return docs_of(mod.render(scenario, arm, run))


def agents_up(scenario, kube, arm, run, build=False, log=print):
    log(f"--- agents (arm {arm})")
    if arm in ("none", "cloud"):
        log(f"    arm {arm}: no agents")
        return []
    mod = plugins.agents_module(log)
    if mod is None:
        return []
    if build and hasattr(mod, "build"):
        log("    build")
        if not kube.dry_run:
            _build(mod, scenario)
    docs = docs_of(mod.render(scenario, arm, run))
    kube.apply(docs)
    for ns, name in _deployments(docs):
        kube.rollout_status(ns or AGENTS_NS, name)
    return docs


def agents_down(kube, docs, log=print):
    """Delete the agents' objects but keep their namespace (shared, fast to reuse)."""
    log("--- agents down")
    kube.delete([d for d in docs if d.get("kind") != "Namespace"])


# --- commands ----------------------------------------------------------------

def _kube(scenario, dry_run, log):
    """kubectl bound to the scenario's cluster (infra.kubeconfig when it is not the default)."""
    kc = (scenario.get("infra") or {}).get("kubeconfig")
    if kc and os.path.abspath(kc) != os.path.abspath(str(kube_mod.DEFAULT_KUBECONFIG)):
        return Kube(dry_run=dry_run, log=log, kubeconfig=kc)
    return Kube(dry_run=dry_run, log=log)


def up(scenario, yes=False, dry_run=False, build=True, arm=None, log=print):
    kube = _kube(scenario, dry_run, log)
    cluster_step(scenario, kube, yes=yes, log=log)
    if kube.reachable():
        leftovers.handle(scenario, kube, yes=yes, log=log)
    apps_up(scenario, kube, build=build, log=log)
    arm = arm or next((a for a in scenario["arms"] if a not in ("none", "cloud")), "none")
    agents_up(scenario, kube, arm, f"{scenario['name']}-up", build=build, log=log)


def down(scenario, cluster=False, yes=False, dry_run=False, log=print):
    kube = _kube(scenario, dry_run, log)
    if kube.reachable():
        docs = []
        for arm in scenario["arms"]:
            docs += agent_docs(scenario, arm, f"{scenario['name']}-down", log)
        agents_down(kube, docs, log)
        apps_down(scenario, kube, log)
    else:
        log("cluster not reachable: nothing to remove from it")
    if cluster:
        log("--- cluster")
        if not yes:
            raise RuntimeError("--cluster destroys the cluster: add --yes")
        if dry_run:
            log("    destroy the cluster (dry run: not run)")
        else:
            infra.of(scenario).down(scenario, log=log)


def _git():
    def git(*args):
        p = subprocess.run(["git", *args], cwd=paths.workspace(), capture_output=True, text=True)
        return p.stdout.strip() if p.returncode == 0 else ""
    return {"sha": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}


def load_duration_s(scenario, seed):
    """Longest load schedule of the apps (profile + seed), for the wait timeout."""
    longest = 0
    for app in scenario["apps"]:
        p = subprocess.run([sys.executable, str(paths.resource("scripts", "loadgen-schedule.py")),
                            "--profile", app["load"]["profile"], "--seed", str(seed)],
                           capture_output=True, text=True)
        if p.returncode == 0:
            longest = max(longest, json.loads(p.stdout).get("duration_s", 0))
    return longest


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def _public(docs):
    """Documents safe to store with the results (never Secrets)."""
    return [d for d in docs if d.get("kind") != "Secret"]


def arm_policy(scenario, arm):
    """(policy, params) the agents of an arm run; ("none" | "cloud", {}) without agents."""
    if arm in ("none", "cloud"):
        return arm, {}
    try:
        from macon import agents as agents_mod
        return agents_mod._policy_of(scenario, arm), agents_mod.params_of(scenario, arm)
    except (ImportError, ValueError):
        return scenario["agents"]["policy"], scenario["agents"]["params"]


def place_on_cloud(scenario, kube, log=print):
    """Arm "cloud": every migrable component on the first cloud node, before the load."""
    cloud = next((n["name"] for n in scenario["nodes"] if n["tier"] == "cloud"), None)
    if cloud is None:
        raise RuntimeError("arm cloud: the scenario has no cloud node")
    log(f"--- arm cloud: migrable components -> {cloud}")
    for app in scenario["apps"]:
        mod = plugins.app_module(app["type"], log)
        if mod is None:
            continue
        conf = mod.agent_conf(app, scenario)
        conf = json.loads(conf) if isinstance(conf, str) else conf
        for name, spec in conf.get("components", {}).items():
            if not spec.get("migrable"):
                continue
            deploy = spec.get("deployment", name)
            patch = {"spec": {"template": {"spec": {"nodeSelector": {"continuum/name": cloud}}}}}
            log(f"    patch {app['namespace']}/{deploy} -> {cloud}")
            if not kube.dry_run:
                kube.run(["-n", app["namespace"], "patch", "deployment", deploy, "--type", "merge",
                          "-p", json.dumps(patch)])
                kube.rollout_status(app["namespace"], deploy)


def run_order(arms, seeds):
    """Seed by seed, the arms rotated one step per seed (seed 1: a b c d, seed 2:
    b c d a, ...), so no arm always runs first or right after another one."""
    out = []
    for i, seed in enumerate(seeds):
        k = i % len(arms)
        out += [(arm, seed) for arm in arms[k:] + arms[:k]]
    return out


def run_one(scenario, kube, arm, seed, outdir, post_s=60, settle_s=30, log=print):
    run = os.path.basename(outdir)
    policy, params = arm_policy(scenario, arm)
    manifest = {"run_id": run, "scenario": scenario["name"], "scenario_path": scenario["path"],
                "arm": arm, "seed": seed, "policy": policy, "params": params,
                "git": _git(), "macon_version": macon.__version__, "argv": sys.argv, "status": "running", "times": {"start": _now()}}
    mpath = os.path.join(outdir, "manifest.json")

    def save():
        if not kube.dry_run:
            _write(mpath, json.dumps(manifest, indent=1) + "\n")

    if not kube.dry_run:
        os.makedirs(outdir)
        shutil.copyfile(scenario["path"], os.path.join(outdir, "scenario.yaml"))
        _write(os.path.join(outdir, "scenario.json"), json.dumps(scenario, indent=1) + "\n")
    save()

    agents = []
    try:
        # 1. prepare: no agents, apps in their initial state, then the agents of this arm
        agents_down(kube, agent_docs(scenario, "reactive", run, log), log)
        apps_reset(scenario, kube, run, log)
        if settle_s and not kube.dry_run:
            log(f"    settling {settle_s}s")
            progress.wait("settling", settle_s)
        if arm == "cloud":
            place_on_cloud(scenario, kube, log)
        agents = agents_up(scenario, kube, arm, run, log=log)
        manifest["times"]["agents_ready"] = _now()

        # per-app configuration, as the agents see it
        if not kube.dry_run:
            for name, confs in plugins.app_confs(scenario, log).items():
                _write(os.path.join(outdir, "apps", name, "app.conf"), json.dumps(confs["app_conf"], indent=1) + "\n")
                _write(os.path.join(outdir, "apps", name, "metrics.conf"),
                       json.dumps(confs["metrics_conf"], indent=1) + "\n")
            _write(os.path.join(outdir, "agents.yaml"), yaml.safe_dump_all(_public(agents), sort_keys=False))

        # 2. load
        log("--- load")
        load = []
        for app in scenario["apps"]:
            mod = plugins.app_module(app["type"], log)
            if mod is not None and hasattr(mod, "load_job"):
                load += docs_of(mod.load_job(app, scenario, seed, run))
        jobs = [(d["metadata"].get("namespace"), d["metadata"]["name"]) for d in load if d.get("kind") == "Job"]
        kube.delete([d for d in load if d.get("kind") == "Job"])        # Jobs are immutable
        manifest["times"]["load_start"] = _now()
        kube.apply(load)
        if not kube.dry_run:
            _write(os.path.join(outdir, "load.yaml"), yaml.safe_dump_all(_public(load), sort_keys=False))
        save()

        # 3. wait for the load, then let the system recover
        expected = load_duration_s(scenario, seed)
        timeout = int(expected * 1.5) + 600
        log(f"    waiting for {len(jobs)} load job(s): about {progress.fmt(expected)} (timeout {timeout}s)")
        manifest["jobs"] = kube.wait_jobs(jobs, timeout, expected_s=expected)
        # when the load containers really started (after scheduling and any image download)
        manifest["times"]["load_running"] = getattr(kube, "jobs_started", None)
        manifest["times"]["load_end"] = _now()
        log(f"    jobs: {manifest['jobs']}; recovery {post_s}s")
        if post_s and not kube.dry_run:
            progress.wait("recovery", post_s)

        # 4. collect
        log("--- collect")
        if not kube.dry_run:
            for ns, name in jobs:
                _write(os.path.join(outdir, f"load-{name}.log"), kube.logs(ns, f"job/{name}"))
            for app in scenario["apps"]:
                mod = plugins.app_module(app["type"], log)
                if mod is not None and hasattr(mod, "collect"):
                    mod.collect(app, scenario, run, os.path.join(outdir, "apps", app["name"]))
            mod = plugins.agents_module(log)
            if arm != "none" and mod is not None and hasattr(mod, "collect"):
                counts = mod.collect(scenario, run, outdir)
                if hasattr(mod, "check"):
                    names = [name for _, name in _deployments(agents)]
                    problems = mod.check(scenario, names, counts or {})
                    if problems:
                        manifest["agent_problems"] = problems
                        for p in problems:
                            log(f"    [FAIL] agent {p}")
        failed = [j for j, s in manifest["jobs"].items() if s not in ("complete", "dry-run")]
        manifest["status"] = ("load-failed" if failed else
                              "agents-failed" if manifest.get("agent_problems") else "ok")
        if not kube.dry_run:
            manifest["health"] = host_health(manifest, log, prometheus_url=(scenario.get("infra") or {}).get("prometheus_url"))
    except BaseException as e:
        manifest["status"] = f"aborted: {type(e).__name__}: {e}"
        raise
    finally:
        try:
            agents_down(kube, agents, log)
        finally:
            manifest["times"]["end"] = _now()
            save()
    log(f"=== {run}: {manifest['status']} -> {outdir}")
    return manifest


def host_health(manifest, log=print, prometheus_url=None):
    """Did the testbed stall (host sleep, VM freeze) during the load? See macon/health.py."""
    t = manifest["times"]
    url = os.environ.get("PROMETHEUS_URL") or prometheus_url or "http://localhost:9090"
    try:
        h = health.check(url, int(t["load_start"]["epoch"]), int(t["load_end"]["epoch"]) + 1)
    except Exception as e:                       # Prometheus unreachable: say so, do not fail the run
        log(f"    [warn] health check skipped: {type(e).__name__}: {e}")
        return {"ok": None, "error": str(e)}
    if not h["ok"]:
        log(f"    [WARN] testbed stalled {h['stall_s']} s during the load (host sleep or freeze?): "
            "`macon report` drops this seed")
    return h


def finished(outdir):
    """The run in outdir completed (ok, or a load failure that `macon report` judges)."""
    try:
        with open(os.path.join(outdir, "manifest.json"), encoding="utf-8") as f:
            return json.load(f).get("status") in ("ok", "load-failed")
    except (OSError, ValueError):
        return False


def run(scenario, dry_run=False, allow_dirty=False, post_s=60, settle_s=30, log=print, resume=False):
    """Every arm x seed. resume=True (macon suite, --resume): skip the runs that finished,
    and move an interrupted one aside (<dir>.interrupted-<time>) to run it again."""
    kube = _kube(scenario, dry_run, log)
    runs = [(arm, seed, os.path.join(results_dir(), run_id(scenario, arm, seed)))
            for arm, seed in run_order(scenario["arms"], scenario["seeds"])]
    if resume:
        done = [d for _, _, d in runs if finished(d)]
        if done:
            log(f"=== resume: {len(done)} of {len(runs)} run(s) already finished, skipped")
        for _, _, d in runs:
            if os.path.exists(d) and not finished(d) and not dry_run:
                aside = f"{d}.interrupted-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
                log(f"    {os.path.basename(d)} did not finish: moved to {os.path.basename(aside)}, run again")
                os.rename(d, aside)
        runs = [r for r in runs if r[2] not in done]
    taken = [d for _, _, d in runs if os.path.exists(d)]
    if taken:
        raise RuntimeError(f"results already exist (choose another scenario name or move them, or --resume): "
                           f"{', '.join(taken)}")
    if _git()["dirty"] and not allow_dirty and not dry_run:
        raise RuntimeError("uncommitted changes: commit them, or --allow-dirty for a test run (the manifest records it)")
    if not kube.reachable():
        raise RuntimeError("cluster not reachable: run `macon up` first")
    diffs = topology.live_diff(scenario, kube.live_nodes())
    if diffs:
        raise RuntimeError("the live cluster differs from the scenario (`macon up` first): " + "; ".join(diffs))
    left = [i for i in leftovers.find(scenario, kube) if i["removable"]]
    if left:
        raise RuntimeError("leftovers of earlier runs or other scenarios would compete with the runs for "
                           "CPU and memory (`macon up --yes` removes them): "
                           + "; ".join(leftovers.describe(i) for i in left))
    log(f"=== {scenario['name']}: {len(runs)} run(s) = arms {scenario['arms']} x seeds {scenario['seeds']}")
    if runs:
        from macon import prepull
        prepull.prepull(scenario, kube, runs[0][1], os.path.basename(runs[0][2]), log=log)
    results = []
    series_start = time.monotonic()
    for i, (arm, seed, outdir) in enumerate(runs, 1):
        eta = ""
        if i > 1:           # the average run so far x the runs left (this one included)
            left = (time.monotonic() - series_start) / (i - 1) * (len(runs) - i + 1)
            eta = f"  ({int(100 * (i - 1) / len(runs))}% done, about {progress.fmt(left)} left)"
        log(f"\n=== [{i}/{len(runs)}] {os.path.basename(outdir)}{eta}")
        m = run_one(scenario, kube, arm, seed, outdir, post_s=post_s, settle_s=settle_s, log=log)
        results.append(m)
        if m["status"] == "agents-failed":
            # Almost always systematic (a bug, a broken image): stop before the
            # remaining runs produce more invalid data. `macon report` skips it.
            raise RuntimeError(f"agents failed in {m['run_id']}: " + "; ".join(m["agent_problems"])
                               + f" (results kept in {outdir}; fix, move them and re-run)")
    return results
