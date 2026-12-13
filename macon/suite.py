"""macon suite: every experiment of the paper for ONE application, step by step, with checks.

    macon suite plan   paper-suite.yaml    # what will run, how many runs, how long (applies nothing)
    macon suite run    paper-suite.yaml    # everything, in order; resumes where it stopped
    macon suite status paper-suite.yaml    # progress and the result of each step's checks
    macon suite check  paper-suite.yaml    # re-check the finished steps (no runs)
    macon suite figures paper-suite.yaml   # PNG figures of the finished steps (pip install matplotlib)

One file describes the suite (template: scenarios/templates/paper-suite.yaml): the
application (a `type: container` app, docs/bring-your-own-app.md), its QoS and load,
the number of paired seeds and the steps. `macon suite` writes one scenario per step
into scenarios/<suite name>/ and runs them with `macon up` / `macon run` / `macon report`.

Steps (in this order; the suite file may leave some out):

  smoke      1 seed, arms none + reactive: does the load stress the app, does the agent react?
  data       arm none, N seeds (101..): runs without agents to train the breach predictor
  train      dataset + decision tree from the data runs -> models/tree-<app>-h30.pkl
  four-arms  none / cloud / reactive / proactive, N seeds: RQ1, RQ2, RQ4
  ablation   two instances of the app competing in one domain; none / reactive /
             reactive-isolated / reactive-central / proactive / proactive-isolated: RQ5
  hetero     heterogeneous nodes and links; none / reactive: RQ1 beyond the defaults
  scale      three domains, three instances; none / reactive / reactive-isolated

After each step the suite checks the results and prints PASS / WARN / FAIL:
  FAIL  the step is not valid (stalls, agents that did not act, a load that does not
        stress the app): the suite stops and says what to change;
  WARN  valid, but the result differs from the pattern of the reference results
        (docs/reference-results.md): worth a look, not necessarily wrong;
  PASS  valid and as expected.
"""
import copy
import csv
import glob
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

import yaml

from macon import paths, runner
from macon.scenario import load as load_scenario

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
STEPS = ("smoke", "data", "train", "four-arms", "ablation", "hetero", "scale")
DEFAULT_STEPS = ("smoke", "data", "train", "four-arms", "ablation", "hetero")
RUN_OVERHEAD_S = 135          # per run besides the load: reset, settle, agents up/down, recovery, collect
HORIZON_S = 30
MODEL_DIR = "models"           # in the workspace

WHAT = {
    "smoke": "1 seed, none + reactive: does the load stress the app and does the agent react?",
    "data": "runs without agents: training data for the breach predictor",
    "train": "dataset + decision tree (proactive policy)",
    "four-arms": "none / cloud / reactive / proactive (RQ1, RQ2, RQ4)",
    "ablation": "two instances in one domain: cooperation vs isolation vs one central agent (RQ5)",
    "hetero": "heterogeneous nodes and links, none / reactive (RQ1)",
    "scale": "three domains and three instances (scalability)",
}

# Two fogs with two edges each and one cloud: the topology of the reference results.
BASE_TOPOLOGY = {"fogs": {"fog-1": {"edges": 2}, "fog-2": {"edges": 2}}, "clouds": 1, "ram_budget_mb": 13000}
BASE_DOMAINS = {"d1": {"fogs": ["fog-1"]}, "d2": {"fogs": ["fog-2"]}}
HETERO_TOPOLOGY = {
    "fogs": {"fog-1": {"edges": 2, "cpus": 3, "memory_mb": 3072, "profile": "gateway-xl"},
             "fog-2": {"edges": 2}},
    "clouds": 1,
    "ram_budget_mb": 13000,
    "nodes": {"edge-2": {"cpus": 2, "memory_mb": 1536, "profile": "rpi5"}},
    "tier_profiles": {"cloud": {"memory_mb": 3072}},
    "link_profiles": {"edge-fog-same": {"rtt_ms": 6, "jitter_ms": 0.5},
                      "cloud-edge": {"rtt_ms": 80, "jitter_ms": 8, "rate_mbit": 10}},
}
SCALE_TOPOLOGY = {"fogs": {"fog-1": {"edges": 2}, "fog-2": {"edges": 2}, "fog-3": {"edges": 2}},
                  "clouds": 1, "ram_budget_mb": 18000}
SCALE_DOMAINS = {"d1": {"fogs": ["fog-1"]}, "d2": {"fogs": ["fog-2"]}, "d3": {"fogs": ["fog-3"]}}


class SuiteError(ValueError):
    pass


# --- the suite file -------------------------------------------------------------------------

def load(path):
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise SuiteError(f"{path}: {e}") from e
    return validate(raw, path)


def validate(raw, path=Path("suite.yaml")):
    def need(cond, msg):
        if not cond:
            raise SuiteError(f"{path}: {msg}")
    need(isinstance(raw, dict), "a mapping is expected")
    unknown = set(raw) - {"name", "app", "seeds", "steps", "topology"}
    need(not unknown, f"unknown keys {sorted(unknown)}")
    name = raw.get("name", "paper")
    need(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,20}", name),
         "name: lowercase letters, digits and '-', at most 21 characters")
    app = raw.get("app")
    need(isinstance(app, dict), "app: the application block is required (see scenarios/templates/paper-suite.yaml)")
    app = dict(app)
    app.setdefault("type", "container")
    for key in ("name", "spec", "qos", "load"):
        need(key in app, f"app.{key} is required")
    need(re.fullmatch(r"[a-z][a-z0-9-]{0,15}", str(app["name"])),
         "app.name: lowercase letters, digits and '-', at most 16 characters")
    need(isinstance(app["load"], dict) and "profile" in app["load"], "app.load.profile is required")
    seeds = raw.get("seeds", 10)
    need(isinstance(seeds, int) and 1 <= seeds <= 30, "seeds: an integer 1..30 (paired seeds per experiment)")
    steps = raw.get("steps", list(DEFAULT_STEPS))
    need(isinstance(steps, list) and steps and all(s in STEPS for s in steps),
         f"steps: a list of {', '.join(STEPS)}")
    need(not ({"four-arms", "ablation"} & set(steps)) or "train" in steps or _model_exists(name, app),
         "steps four-arms and ablation need the model: keep data and train in the steps")
    topology = raw.get("topology")
    need(topology is None or isinstance(topology, dict), "topology: a scenario topology block (docs/scenario.md)")
    return {"name": name, "app": app, "seeds": seeds, "steps": [s for s in STEPS if s in steps],
            "topology": topology, "path": Path(path).resolve()}


def _model_exists(name, app):
    return model_path({"name": name, "app": app}).exists()


def model_name(suite):
    return f"tree-{suite['app']['name']}-h{HORIZON_S}"


def model_path(suite):
    return paths.workspace() / MODEL_DIR / f"{model_name(suite)}.pkl"


def scenario_dir(suite):
    return paths.workspace() / "scenarios" / suite["name"]


# --- scenarios ------------------------------------------------------------------------------

def _app(suite, name=None, spec=None, domain="d1", load_seed=1):
    a = suite["app"]
    out = {"name": name or a["name"], "type": a["type"], "domain": domain, "spec": spec or a["spec"],
           "qos": copy.deepcopy(a["qos"]), "load": dict(a["load"], seed=load_seed)}
    return out


def placed_spec(suite, node):
    """A copy of the app's spec with every edge-placed component (and the entry) on `node`.
    Written next to the generated scenarios; build paths stay workspace-relative."""
    src = paths.find(suite["app"]["spec"])
    spec = yaml.safe_load(Path(src).read_text(encoding="utf-8"))
    parts = spec.get("components") or spec.get("services") or {}     # container | ubench spec
    entry = spec.get("entry") or next((n for n, c in parts.items() if c.get("entry")), None)
    for name, c in parts.items():
        tier = c.get("tier") or ("edge" if name == entry else "fog")   # the plug-ins' default
        if c.get("node") or tier == "edge":
            c.pop("tier", None)
            c["node"] = node
    out = scenario_dir(suite) / f"{suite['app']['name']}-{node}.yaml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"# generated by `macon suite` from {suite['app']['spec']} (placement on {node})\n"
                   + yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    return str(out.relative_to(paths.workspace()))


def scenarios(suite, write_specs=True):
    """{step: scenario dict} for the steps that run scenarios (all but train)."""
    n, name, app = suite["seeds"], suite["name"], suite["app"]["name"]
    seeds = list(range(1, n + 1))
    topo = suite["topology"] or BASE_TOPOLOGY
    model = {"model": str(Path(MODEL_DIR) / f"{model_name(suite)}.pkl"), "p_min": 0.7}
    agents = {"policy": "reactive", "params": {"return": "rule"}, "cloud_agent": True}

    def sc(step, arms, sseeds, apps, topology=topo, domains=BASE_DOMAINS, arm_params=None, per_app=None):
        ag = copy.deepcopy(agents)
        if arm_params:
            ag["arm_params"] = arm_params
        if per_app:
            ag["per_app"] = per_app
        return {"name": f"{name}-{step}", "topology": copy.deepcopy(topology), "domains": copy.deepcopy(domains),
                "apps": apps, "agents": ag, "arms": arms, "seeds": sseeds}

    out = {}
    steps = suite["steps"]
    if "smoke" in steps:
        out["smoke"] = sc("smoke", ["none", "reactive"], [1], [_app(suite)])
    if "data" in steps:
        out["data"] = sc("data", ["none"], [100 + s for s in seeds], [_app(suite)])
    if "four-arms" in steps:
        out["four-arms"] = sc("four-arms", ["none", "cloud", "reactive", "proactive"], seeds, [_app(suite)],
                              arm_params={"proactive": model})
    two = [app, f"{app}-b"]
    if "ablation" in steps:
        spec2 = placed_spec(suite, "edge-2") if write_specs else "edge-2 copy"
        out["ablation"] = sc("ablation", ["none", "reactive", "reactive-isolated", "reactive-central",
                                          "proactive", "proactive-isolated"], seeds,
                             [_app(suite, two[0], load_seed=1), _app(suite, two[1], spec2, load_seed=2)],
                             arm_params={"proactive": model, "proactive-isolated": model},
                             per_app={two[0]: {"priority": 1}, two[1]: {"priority": 2}})
    if "hetero" in steps:
        out["hetero"] = sc("hetero", ["none", "reactive"], seeds, [_app(suite)], topology=HETERO_TOPOLOGY)
    if "scale" in steps:
        spec2 = placed_spec(suite, "edge-2") if write_specs else "edge-2 copy"
        spec5 = placed_spec(suite, "edge-5") if write_specs else "edge-5 copy"
        out["scale"] = sc("scale", ["none", "reactive", "reactive-isolated"], seeds,
                          [_app(suite, two[0], load_seed=1), _app(suite, two[1], spec2, load_seed=2),
                           _app(suite, f"{app}-c", spec5, domain="d3", load_seed=3)],
                          topology=SCALE_TOPOLOGY, domains=SCALE_DOMAINS,
                          per_app={two[0]: {"priority": 1}, two[1]: {"priority": 2}})
    return out


def write(suite):
    """Write scenarios/<suite>/<suite>-<step>.yaml, validate each. Returns {step: path}."""
    d = scenario_dir(suite)
    d.mkdir(parents=True, exist_ok=True)
    out = {}
    for step, sc in scenarios(suite).items():
        p = d / f"{sc['name']}.yaml"
        p.write_text(f"# generated by `macon suite` from {suite['path'].name}: edit that file, not this one\n"
                     f"# step {step}: {WHAT[step]}\n" + yaml.safe_dump(sc, sort_keys=False), encoding="utf-8")
        load_scenario(p)                       # raises ScenarioError when invalid
        out[step] = p
    return out


# --- durations ------------------------------------------------------------------------------

def run_seconds(sc):
    total = 0
    for arm in sc["arms"]:
        for seed in sc["seeds"]:
            total += runner.load_duration_s(sc, seed) + RUN_OVERHEAD_S
    return total


def hours(s):
    return f"{s / 3600:.1f} h" if s >= 3600 else f"{s / 60:.0f} min"


# --- results --------------------------------------------------------------------------------

def rows(step_name):
    """runs.csv of the step's report, as dicts with numbers; [] when there is no report."""
    p = Path(runner.results_dir()) / f"{step_name}-report" / "runs.csv"
    if not p.exists():
        return []
    out = []
    with open(p, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            for k, v in r.items():
                try:
                    r[k] = float(v) if k not in ("arm", "policy", "run", "valid") else v
                except (TypeError, ValueError):
                    pass
            r["seed"] = int(r["seed"])
            out.append(r)
    return out


def valid(rs):
    """Runs of the seeds where every run is valid (as `macon report`: a stalled run drops its
    seed from every arm, so comparisons stay paired)."""
    bad = {r["seed"] for r in rs if str(r.get("valid")) != "True"}
    return [r for r in rs if r["seed"] not in bad]


def by_arm(rs, metric):
    out = {}
    for r in valid(rs):
        if isinstance(r.get(metric), float):
            out.setdefault(r["arm"], {})[r["seed"]] = r[metric]
    return out


def median(rs, arm, metric):
    v = list(by_arm(rs, metric).get(arm, {}).values())
    return statistics.median(v) if v else None


def paired(rs, a, b, metric):
    """(seeds where b > a, n pairs, two-sided exact Wilcoxon p, median b - a)."""
    from macon.report import wilcoxon_exact
    d = by_arm(rs, metric)
    seeds = sorted(set(d.get(a, {})) & set(d.get(b, {})))
    diffs = [d[b][s] - d[a][s] for s in seeds]
    if not diffs:
        return 0, 0, 1.0, 0.0
    return sum(1 for x in diffs if x > 0), len(diffs), wilcoxon_exact(diffs)[2], statistics.median(diffs)


def events(step_name, arm, kinds, seeds=None):
    """{kind: count} over the agent events of the step's runs of `arm` (only `seeds` if given)."""
    out = {k: 0 for k in kinds}
    for f in glob.glob(os.path.join(runner.results_dir(), f"{step_name}-{arm}-s*", "agent-*", "events.jsonl")):
        run = Path(f).parent.parent.name
        if ".interrupted-" in run or (seeds is not None and int(run.rsplit("-s", 1)[1]) not in seeds):
            continue
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                try:
                    k = json.loads(line).get("kind")
                except ValueError:
                    continue
                if k in out:
                    out[k] += 1
    return out


# --- checks ---------------------------------------------------------------------------------

def _common(rs, arms, n, out):
    for arm in arms:
        got = len([r for r in valid(rs) if r["arm"] == arm])
        total = len([r for r in rs if r["arm"] == arm])
        if total == 0:
            out.append((FAIL, f"{arm}: no finished run", "run the step (`macon suite run`)"))
        elif got < max(1, round(0.8 * n)):
            out.append((FAIL, f"{arm}: only {got} of {n} seeds valid (the others stalled)",
                        "the host slept or was overloaded: disable sleep, close other programs, then "
                        "remove those runs' directories and `macon suite run` again"))
    if not any(c[0] == FAIL for c in out):
        out.append((PASS, f"all {len(arms)} arm(s) have at least {max(1, round(0.8 * n))} of {n} valid seeds"))


def _stressed(rs, out, arm="none"):
    """Without agents the load must push the app below the QoS threshold for a while."""
    t = median(rs, arm, "t_qos_lt_0_8")
    q = median(rs, arm, "qos_mean")
    if t is None:
        return
    if t < 30:
        out.append((FAIL, f"without agents the QoS is below 0.8 for only {t:.0f} s (median): the load does "
                          "not stress the app, so there is nothing for the agents to fix",
                    "raise app.load.scale in the suite file (e.g. x1.5), or the app's cpu cost per request"))
    elif q is not None and q < 0.15:
        out.append((WARN, f"without agents the mean QoS is {q:.2f}: the app is saturated almost all the time",
                    "the agents can only help if some node can carry the load: consider lowering app.load.scale"))
    else:
        out.append((PASS, f"the load stresses the app: without agents QoS < 0.8 for {t:.0f} s, mean QoS {q:.2f}"))


def _better(rs, a, b, out, metric="qos_mean", label=None, level=WARN, reference=""):
    wins, n, p, diff = paired(rs, a, b, metric)
    label = label or f"{b} vs {a}"
    if n == 0:
        return
    # below 6 pairs even 6/6 wins cannot reach p < 0.05: judge by the wins alone
    good = wins >= 0.8 * n and (p < 0.05 or n < 6)
    text = f"{label}: mean QoS {diff:+.3f} (median of pairs), better in {wins}/{n} seeds, p = {p:.3g}"
    if reference:
        text += f" [reference: {reference}]"
    out.append((PASS if good else level, text,
                "" if good else "differs from the reference pattern: look at the runs in Grafana "
                                "(dashboard 'Continuum / Scenario run') before going on"))


def _migrated(step_name, arms, out, rs):
    for arm in arms:
        seeds = {r["seed"] for r in valid(rs) if r["arm"] == arm}
        if not seeds:
            continue                               # _common already FAILed it
        e = events(step_name, arm, ("migration_done", "agent_started"), seeds)
        if e["agent_started"] == 0:
            out.append((FAIL, f"{arm}: no agent_started event in the runs", "the agents never ran: "
                        "`macon selftest`, then the agent logs in results/<run>/agent-*/agent.log"))
        elif e["migration_done"] == 0:
            out.append((FAIL, f"{arm}: the agents never migrated", "the load does not degrade the QoS below "
                        "the threshold, or the app has no migrable component (spec: migrable: true)"))
        else:
            out.append((PASS, f"{arm}: {e['migration_done']} migrations over the runs"))


def check(suite, step):
    """[(status, text, hint)] for one step (from its report and its runs)."""
    name = f"{suite['name']}-{step}"
    out = []
    if step == "train":
        return check_model(suite)
    sc = scenarios(suite, write_specs=False)[step]
    rs = rows(name)
    if not rs:
        return [(FAIL, "no report yet", f"`macon suite run {suite['path'].name}`")]
    n = len(sc["seeds"])
    _common(rs, sc["arms"], n, out)
    agent_arms = [a for a in sc["arms"] if a not in ("none", "cloud")]
    if step in ("smoke", "data", "four-arms", "hetero"):
        _stressed(rs, out)
    if agent_arms:
        _migrated(name, agent_arms, out, rs)
    if step == "smoke":
        q0, q1 = median(rs, "none", "qos_mean"), median(rs, "reactive", "qos_mean")
        if q0 is not None and q1 is not None:
            out.append((PASS if q1 > q0 else WARN, f"one seed: mean QoS {q0:.3f} without agents, {q1:.3f} with",
                        "" if q1 > q0 else "the agent did not improve QoS in this seed; continue, but check "
                                           "the migrations of results/<suite>-smoke-reactive-s1"))
    if step == "four-arms":
        _better(rs, "none", "reactive", out, reference="+0.283, 9/9")
        _better(rs, "reactive", "proactive", out, reference="+0.088, 9/9")
        _better(rs, "reactive", "cloud", out, label="cloud vs reactive (upper bound)", reference="cloud highest")
        c_cloud, c_re = median(rs, "cloud", "cost_units"), median(rs, "reactive", "cost_units")
        if c_cloud is not None and c_re is not None:
            out.append((PASS if c_cloud > c_re else WARN,
                        f"cost: cloud {c_cloud:.0f} vs reactive {c_re:.0f} units [reference: cloud ~1.8x reactive]",
                        "" if c_cloud > c_re else "static cloud placement should be the most expensive arm"))
    if step == "ablation":
        e = events(name, "reactive", ("cnp_cfp_start", "cnp_award"),
                   {r["seed"] for r in valid(rs) if r["arm"] == "reactive"})
        if e["cnp_cfp_start"] == 0:
            out.append((FAIL, "the cooperative agents never asked for help (no Contract Net call)",
                        "the two instances do not compete for the fog node: raise app.load.scale"))
        else:
            out.append((PASS, f"Contract Net used: {e['cnp_cfp_start']} calls, {e['cnp_award']} awards "
                              "[reference: 33 calls in 10 runs]"))
        _better(rs, "reactive-isolated", "reactive", out, label="cooperative vs isolated",
                reference="+0.070, 10/10")
        _better(rs, "proactive-isolated", "proactive", out, label="cooperative vs isolated (proactive)")
        wins, n2, p, diff = paired(rs, "reactive", "reactive-central", "qos_mean")
        if n2:
            close = abs(diff) <= 0.03
            out.append((PASS if close else WARN,
                        f"central vs cooperative: mean QoS {diff:+.3f}, p = {p:.3g} [reference: -0.003, p = 0.16]",
                        "" if close else "the central agent differs from the cooperative ones by more than 0.03"))
    if step in ("hetero", "scale"):
        _better(rs, "none", "reactive", out, reference="+0.461, 10/10" if step == "hetero" else "")
    if step == "scale":
        _better(rs, "reactive-isolated", "reactive", out, label="cooperative vs isolated")
    return [tuple(c) + ("",) * (3 - len(c)) for c in out]


def check_model(suite):
    rep = model_path(suite).with_name(f"{model_name(suite)}-report.json")
    if not rep.exists():
        return [(FAIL, "no model yet", "the train step builds it")]
    r = json.loads(rep.read_text(encoding="utf-8"))
    out = []
    if r.get("rows", 0) < 500:
        out.append((FAIL, f"only {r.get('rows')} samples in the dataset", "more data seeds (suite: seeds)"))
    pos, ok = r.get("positives_qos_ok", 0), r.get("rows_qos_ok", 0) or 1
    share = pos / ok
    out.append((PASS if 0.05 <= share <= 0.8 else WARN,
                f"{pos} of {ok} healthy samples precede a breach ({share:.0%}) [reference: 36%]",
                "" if 0.05 <= share <= 0.8 else "too few or too many breaches for a useful predictor"))
    tree = next((v for k, v in r.get("results", {}).items() if k.startswith("tree") and k.endswith("c1")), None)
    if tree:
        f1, early = tree["rows"]["f1"], tree["events_alone"]["early_pct"]
        good = f1 >= 0.6 and early >= 50
        out.append((PASS if good else WARN,
                    f"tree (leave-one-run-out): F1 {f1:.2f}, breaches predicted early {early:.0f}% "
                    "[reference: F1 0.91, 97%]",
                    "" if good else "the proactive arm may behave like reactive; continue, and say so in the paper"))
    return [tuple(c) + ("",) * (3 - len(c)) for c in out]


def finished_step(suite, step):
    if step == "train":
        return model_path(suite).exists()
    return (Path(runner.results_dir()) / f"{suite['name']}-{step}-report" / "runs.csv").exists() and all(
        runner.finished(os.path.join(runner.results_dir(), runner.run_id(sc, a, s)))
        for sc in [scenarios(suite, write_specs=False)[step]] for a in sc["arms"] for s in sc["seeds"])


# --- train ----------------------------------------------------------------------------------

TRAIN_IMAGE = "python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b"


def train(suite, log=print):
    """Dataset from the data runs (the proactive policy's own PromQL) + tree in a pinned image."""
    data = f"{suite['name']}-data"
    res = Path(runner.results_dir())
    out_dir = res / "ml"
    name = f"{suite['app']['name']}-h{HORIZON_S}"
    root = paths.resource_root()
    log(f"--- dataset {out_dir / (name + '.csv')} from {data}-none-s*")
    subprocess.run([sys.executable, str(root / "ml" / "build_dataset.py"), "--results", str(res),
                    "--runs", f"{data}-none-s*", "--policy", "proactive", "--app", suite["app"]["name"],
                    "--horizon", str(HORIZON_S), "--name", name, "--out-dir", str(out_dir)],
                   check=True, cwd=root)
    models = paths.workspace() / MODEL_DIR
    models.mkdir(parents=True, exist_ok=True)
    log(f"--- tree -> {models / (model_name(suite) + '.pkl')} (image {TRAIN_IMAGE.split('@')[0]})")
    script = ("pip install -q --disable-pip-version-check --no-cache-dir --target /tmp/py "
              "-r /repo/ml/requirements.txt && PYTHONPATH=/tmp/py python /repo/ml/train_tree.py "
              f"--data /data/{name}.csv --model /models/{model_name(suite)}.json")
    subprocess.run(["docker", "run", "--rm", "-u", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp",
                    "-v", f"{root}:/repo:ro", "-v", f"{out_dir}:/data:ro", "-v", f"{models}:/models",
                    "-w", "/repo", TRAIN_IMAGE, "sh", "-c", script], check=True)


# --- commands -------------------------------------------------------------------------------

def contract_ok(sc, out=print):
    """`macon validate --live` over the smoke runs (the last 30 min): the app's metrics as the agents read them."""
    from macon import contract
    url = (sc.get("infra") or {}).get("prometheus_url") or os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
    out("\n--- the application's QoS contract (macon validate --live), over the smoke runs")
    return contract.check(sc, url, 1800, log=out) == 0


def print_checks(step, checks, out=print):
    out(f"\n--- checks: {step}")
    for status, text, hint in checks:
        out(f"{status}  {text}" + (f"\n      -> {hint}" if hint else ""))


def plan(suite, out=print):
    files = write(suite)
    out(f"suite {suite['name']}: app {suite['app']['name']} ({suite['app']['spec']}), "
        f"{suite['seeds']} paired seeds; scenarios in {scenario_dir(suite)}")
    out(f"{'step':<10} {'runs':>5} {'time':>8}  {'done':<5} what")
    total = 0
    for step in suite["steps"]:
        if step == "train":
            out(f"{step:<10} {'-':>5} {'~5 min':>8}  {'yes' if finished_step(suite, step) else 'no':<5} {WHAT[step]}")
            total += 300
            continue
        sc = load_scenario(files[step])
        s = run_seconds(sc)
        total += s
        done = "yes" if finished_step(suite, step) else "no"
        out(f"{step:<10} {len(sc['arms']) * len(sc['seeds']):>5} {hours(s):>8}  {done:<5} {WHAT[step]}")
    out(f"total about {hours(total)} (plus a few minutes of `macon up` when the topology changes)")
    return 0


def status(suite, out=print):
    out(f"suite {suite['name']} ({suite['path']})")
    worst = PASS
    for step in suite["steps"]:
        if not finished_step(suite, step):
            name = f"{suite['name']}-{step}"
            n = len(glob.glob(os.path.join(runner.results_dir(), f"{name}-*-s*", "manifest.json")))
            out(f"{step:<10} not finished" + (f" ({n} run(s) so far)" if n else ""))
            continue
        checks = check(suite, step)
        s = FAIL if any(c[0] == FAIL for c in checks) else WARN if any(c[0] == WARN for c in checks) else PASS
        worst = FAIL if FAIL in (worst, s) else WARN if WARN in (worst, s) else PASS
        out(f"{step:<10} done, checks {s}")
    return 1 if worst == FAIL else 0


def check_cmd(suite, out=print):
    code = 0
    for step in suite["steps"]:
        if finished_step(suite, step):
            checks = check(suite, step)
            print_checks(step, checks, out)
            code |= any(c[0] == FAIL for c in checks)
    return int(code)


def run(suite, yes=False, out=print, skip_selftest=False):
    files = write(suite)
    if not skip_selftest:
        from macon import selftest
        out(f"=== self-test (checks only) against {files.get('smoke') or next(iter(files.values()))}")
        first = load_scenario(files.get("smoke") or next(iter(files.values())))
        t = selftest.SelfTest(first, runner._kube(first, False, out), quick=True, clean=yes, yes=yes, out=out)
        if t.check():
            out("\nABORTED: the self-test FAILed (above). Fix it, or re-run with --yes to let it fix the "
                "cluster and remove leftovers.")
            return 1
    for k, step in enumerate(suite["steps"], 1):
        out(f"\n=========== step [{k}/{len(suite['steps'])}] {step}: {WHAT[step]}")
        if finished_step(suite, step):
            out("    already done")
        elif step == "train":
            train(suite, log=out)
        else:
            sc = load_scenario(files[step])
            runner.up(sc, yes=yes, log=out)
            runner.run(sc, allow_dirty=True, resume=True, log=out)
            from macon import report
            report.main([str(files[step])])
            if step == "smoke" and not contract_ok(sc, out):
                out("\nSTOPPED after the smoke runs: your application does not export the QoS contract the "
                    "agents need (FAIL lines above; docs/bring-your-own-app.md, section 1). Fix the app, delete "
                    f"results/{sc['name']}-*, and run the same command again.")
                return 1
        checks = check(suite, step)
        print_checks(step, checks, out)
        if any(c[0] == FAIL for c in checks):
            out(f"\nSTOPPED at step {step}: a check FAILed (above). Fix it and run the same command again: "
                "finished runs are kept and skipped.")
            return 1
    out("\nsuite finished: `macon suite status` summarises it; send the results/ directory (docs/paper-suite.md, step 9)")
    return 0


def figures(suite, out=print):
    from macon import figures as fig
    dest = Path(runner.results_dir()) / f"{suite['name']}-figures"
    dest.mkdir(parents=True, exist_ok=True)
    done = [s for s in suite["steps"] if s not in ("train", "data") and finished_step(suite, s)]
    if not done:
        out("no finished step with a report yet")
        return 1
    for step in done:
        rep = Path(runner.results_dir()) / f"{suite['name']}-{step}-report"
        arms, data = fig.load(rep)
        out(fig.qos_figure(f"{suite['name']}-{step}", arms, data, dest))
        out(fig.cost_figure(f"{suite['name']}-{step}", arms, data, dest))
    return 0


def main(action, path, yes=False, skip_selftest=False):
    suite = load(path)
    if action == "figures":
        return figures(suite)
    if action == "plan":
        return plan(suite)
    if action == "status":
        return status(suite)
    if action == "check":
        return check_cmd(suite)
    if action == "run":
        return run(suite, yes=yes, skip_selftest=skip_selftest)
    raise SuiteError(f"unknown action {action}")


def copy_template(dest):
    src = paths.resource("scenarios", "templates", "paper-suite.yaml")
    dest = Path(dest)
    if dest.exists():
        raise SuiteError(f"{dest} exists: edit it, or choose another file name")
    shutil.copyfile(src, dest)
    return dest
