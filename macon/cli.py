"""macon: one scenario file -> topology preview, cluster, apps, agents, runs.

    python3 -m macon topology scenarios/example.yaml
    macon init ws && cd ws && macon doctor && macon stack up   # installed with pip

Files: macon/paths.py (shipped resources vs. the workspace).
"""
import argparse
import json
import os
import subprocess
import sys

import macon
from macon import images, infra, paths, proc, runner, scenario as scenario_mod, topology
from macon.scenario import ScenarioError, load


def cmd_topology(sc, args):
    tiers_changed, links_changed, custom = topology.overrides(sc)
    mv, counts_only = topology.make_vars(sc)
    print(f"scenario {sc['name']} ({sc['path']})")
    src = "design values from the scenario" if tiers_changed or custom else "default tier profiles"
    print(f"\nnodes: {len(sc['nodes'])} workers ({src}; * = own values; k3d container in brackets)")
    for i, n in enumerate(sc["nodes"]):
        p = topology.node_profile(sc, n)
        parent = f"parent {n['parent']}" if n["parent"] else ""
        domain = f"domain {n['domain']}" if n["domain"] else ""
        mark = "*" if n["name"] in custom else " "
        print(f"  {n['name']:<9} {n['tier']:<6} {p['profile']:<10} {p['cpus']} cpu {p['memory_mb']:>5} MB{mark} "
              f"{parent:<13} {domain:<10} [agent-{i}]")
    print("\ndomains (one agent each):")
    for d, v in sc["domains"].items():
        print(f"  {d}: fogs {', '.join(v['fogs'])}; nodes {', '.join(v['nodes'])}")
    print(f"clouds: {', '.join(sc['clouds']) or 'none'}"
          f"{' (one monitor-only agent each)' if sc['clouds'] and sc['agents']['cloud_agent'] else ''}")
    links = topology.links(sc)
    src = "design values from the scenario" if links_changed else "default design values"
    print(f"\nlinks: {len(links)} ({src}; RTT split in half per direction)")
    for link in links:
        rate = f"{link['rate_mbit']} Mbit/s" if link["rate_mbit"] else "no rate limit"
        print(f"  {link['a']:>8} <-> {link['b']:<8} {link['relation']:<16} {link['rtt_ms']:>4} ms  "
              f"jitter {link['jitter_ms']} ms  loss {link['loss_pct']}%  {rate}")
    ram = topology.ram_mb(sc)
    print(f"\nRAM ceilings: {ram} / {sc['topology']['ram_budget_mb']} MB budget")
    print("\napps:" if sc["apps"] else "\napps: none")
    for a in sc["apps"]:
        print(f"  {a['name']} ({a['type']}) domain {a['domain']}, namespace {a['namespace']}, "
              f"qos {a['qos']['kind']}, load {a['load']['profile']} x{a['load']['scale']}")
    print(f"agents: policy {sc['agents']['policy']} params {json.dumps(sc['agents']['params'])}")
    print(f"runs: arms {sc['arms']} x seeds {sc['seeds']}")
    inf = sc.get("infra") or {"backend": "k3d"}
    where = f"k3d cluster {inf.get('cluster_name')}" if inf["backend"] == "k3d" else f"kubeconfig {inf.get('kubeconfig')}"
    print(f"\ninfra: backend {inf['backend']}, {where} (`macon infra plan` previews the changes)")
    if counts_only:
        print("make: " + " ".join(f"{k}={v}" for k, v in mv.items()))
    return 0


def cmd_plan(sc, args):
    """What the infra backend would change to match the scenario (read-only)."""
    changes = infra.of(sc).plan(sc)
    if not changes:
        print("no changes: the cluster matches the scenario")
    for c in changes:
        print(f"  - {c}")
    return 0


def infra_scenario(args):
    """The scenario of `macon infra`: a file, or the Makefile counts (--fog/--edge-per-fog/--cloud)."""
    counts = (args.fog, args.edge_per_fog, args.cloud)
    if args.scenario:
        if any(c is not None for c in counts):
            raise ScenarioError("give a scenario file or --fog/--edge-per-fog/--cloud, not both")
        sc = load(args.scenario)
    else:
        if any(c is None for c in counts):
            raise ScenarioError("give a scenario file, or all of --fog, --edge-per-fog and --cloud")
        sc = scenario_mod.from_counts(args.fog, args.edge_per_fog, args.cloud,
                                      args.ram_budget_mb if args.ram_budget_mb is not None else
                                      scenario_mod.infra_defaults.RAM_BUDGET_MB)
    if args.cluster_name:
        if sc["infra"]["backend"] != "k3d":
            raise ScenarioError("--cluster-name only applies to the k3d backend")
        block = {k: v for k, v in sc["infra"].items() if k != "kubeconfig"}
        block["cluster_name"] = args.cluster_name
        sc["infra"] = scenario_mod._infra(block)
    return sc


def cmd_infra(sc, args):
    be = infra.of(sc)
    if args.action == "topology":
        return cmd_topology(sc, args)
    if args.action == "plan":
        return cmd_plan(sc, args)
    if args.action == "up":
        print(f"kubeconfig: {be.up(sc, yes=args.yes)}")
        return 0
    if args.action == "down":
        be.down(sc)
        return 0
    if args.action == "status":
        be.status(sc)
        return 0
    if args.action == "netem":
        if not hasattr(be, "netem"):
            raise RuntimeError(f"backend {sc['infra']['backend']} has no netem")
        be.netem(sc, dry_run=args.dry_run)
        return 0
    raise RuntimeError(f"unknown infra action {args.action}")


def cmd_verify(sc, args):
    """scripts/verify.sh (what `make verify` runs) with the scenario's counts and design
    values (read-only checks), in the workspace (its kubeconfig and compose project)."""
    mv, _ = topology.make_vars(sc)
    counts = {k: str(mv[k]) for k in ("FOG", "EDGE_PER_FOG", "CLOUD")}
    ws = paths.workspace()
    env = dict(os.environ, MACON_HOME=str(ws), **counts)
    env.update(topology.verify_env(sc))
    argv = ["bash", str(paths.resource("scripts", "verify.sh"))]
    print("$ " + " ".join(f"{k}={v}" for k, v in counts.items()) + " " + " ".join(argv)
          + " (with DESIGN_LINKS_JSON / DESIGN_NODES_JSON from the scenario)")
    if args.dry_run:
        for k, v in topology.verify_env(sc).items():
            print(f"export {k}='{v}'")
        return 0
    return subprocess.run(argv, cwd=ws, env=env).returncode


def cmd_up(sc, args):
    runner.up(sc, yes=args.yes, dry_run=args.dry_run, build=not args.no_build, arm=args.arm)
    return 0


def cmd_down(sc, args):
    runner.down(sc, cluster=args.cluster, yes=args.yes, dry_run=args.dry_run)
    return 0


def cmd_run(sc, args):
    results = runner.run(sc, dry_run=args.dry_run, allow_dirty=args.allow_dirty,
                         post_s=args.post_s, settle_s=args.settle_s, resume=args.resume)
    return 0 if all(r["status"] == "ok" for r in results) else 1


def cmd_report(sc, args):
    from macon import report
    report.main([sc["path"], "--prometheus", args.prometheus] + (["--keep-stalled"] if args.keep_stalled else []))
    return 0


def cmd_validate(sc, args):
    from macon import plugins
    for app in sc["apps"]:                       # the app's spec too (graph / components), offline
        mod = plugins.app_module(app["type"], lambda *_: None)
        if mod is not None and hasattr(mod, "agent_conf"):
            try:
                mod.agent_conf(app, sc)
            except (OSError, ValueError, KeyError, TypeError) as e:
                print(f"{sc['name']}: app {app['name']}: {e}", file=sys.stderr)
                return 1
    print(f"{sc['name']}: valid")
    if not args.live:
        return 0
    from macon import contract
    return 1 if contract.check(sc, args.prometheus, args.window_s) else 0


def cmd_doctor(args):
    from macon import doctor
    return doctor.main()


def cmd_suite(args):
    from macon import suite
    try:
        if args.action == "init":
            dest = suite.copy_template(args.file or "paper-suite.yaml")
            print(f"wrote {dest}: edit its app block, then `macon suite plan {dest}` (docs/paper-suite.md)")
            return 0
        return suite.main(args.action, args.file or "paper-suite.yaml", yes=args.yes,
                          skip_selftest=args.skip_selftest)
    except (suite.SuiteError, ScenarioError) as e:
        print(f"invalid suite: {e}", file=sys.stderr)
        return 2


def cmd_selftest(args):
    from macon import selftest
    return selftest.main(args.scenario, quick=args.quick, clean=args.clean, yes=args.yes, keep=args.keep)


def cmd_tools(args):
    from macon import tools
    try:
        return tools.main(args.action, args.names, force=args.force, dry_run=args.dry_run)
    except (tools.ToolsError, OSError) as e:
        print(f"ABORTED: {e}", file=sys.stderr)
        return 1


def cmd_status(args):
    from macon import status
    return status.main()


def cmd_setup(args):
    from macon import hostsetup
    return hostsetup.main(yes=args.yes, dry_run=args.dry_run)


def cmd_init(args):
    from macon import workspace
    workspace.init(args.dir)
    return 0


def stack_scenario(args):
    """The cluster of `macon stack`: a scenario, the counts, or the Makefile defaults (1/1/1)."""
    if not args.scenario:
        for k in ("fog", "edge_per_fog", "cloud"):
            if getattr(args, k) is None:
                setattr(args, k, 1)
    return infra_scenario(args)


def cmd_stack(args):
    from macon import workspace
    st = workspace.Stack()
    if args.no_cluster:
        sc = None
    else:
        try:
            sc = stack_scenario(args)
        except ScenarioError as e:
            print(f"invalid scenario: {e}", file=sys.stderr)
            return 2
    if args.action == "up":
        st.up(sc, yes=args.yes, cluster=not args.no_cluster)
    else:
        st.down(sc, cluster=not args.no_cluster)
    return 0


# Commands that take no scenario: fn(args)
NO_SCENARIO = ("doctor", "init", "stack", "selftest", "suite", "tools", "setup", "status")


def parser():
    p = argparse.ArgumentParser(prog="macon", description="MACON testbed scenarios (docs/scenario.md)")
    p.add_argument("--version", action="version", version=f"macon-testbed {macon.__version__}")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="show the full output of docker, k3d and compose (default: short progress lines; "
                        "same as MACON_VERBOSE=1)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("doctor", help="check the prerequisites (PASS / WARN / FAIL; exit 1 on FAIL)")
    s.set_defaults(fn=cmd_doctor)
    s = sub.add_parser("status", help="what the testbed is doing now: management plane, nodes, load jobs "
                                      "(k6's last line), unhealthy pods, agents, latest run (read-only)")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("setup", help="check this machine and install what is missing: Docker, compose, "
                                     "k3d, kubectl, buildx (asks first; sudo only for system packages)")
    s.add_argument("--yes", action="store_true", help="do not ask")
    s.add_argument("--dry-run", action="store_true", help="only show what it would install")
    s.set_defaults(fn=cmd_setup)
    s = sub.add_parser("tools", help="install the pinned k3d, kubectl and docker buildx without sudo "
                                     "(install | status)")
    s.add_argument("action", choices=("install", "status"))
    s.add_argument("names", nargs="*", help="only these tools (default: all; k3d kubectl buildx)")
    s.add_argument("--force", action="store_true", help="install: download again even if already installed")
    s.add_argument("--dry-run", action="store_true", help="install: print what it would download")
    s.set_defaults(fn=cmd_tools)
    s = sub.add_parser("selftest", help="check everything a run needs, clean leftovers, then one smoke run "
                                        "(PASS / WARN / FAIL; exit 1 on FAIL)")
    s.add_argument("scenario", nargs="?", help="scenario YAML file (default: scenarios/selftest.yaml)")
    s.add_argument("--quick", action="store_true", help="the checks only, no smoke run (about 1 min)")
    s.add_argument("--clean", action="store_true", help="fix what it can: bring the cluster to the scenario, remove leftovers "
                                                         "of earlier runs (asks first)")
    s.add_argument("--yes", action="store_true", help="with --clean: do not ask")
    s.add_argument("--keep", action="store_true", help="keep the smoke run's apps deployed afterwards")
    s.set_defaults(fn=cmd_selftest)
    s = sub.add_parser("suite", help="the paper's experiments for one application, step by step, with checks "
                                     "(docs/paper-suite.md)")
    s.add_argument("action", choices=("init", "plan", "run", "status", "check", "figures"),
                   help="init: copy the template; plan: steps, runs, hours; run: everything (resumes); "
                        "status: progress; check: re-check finished steps; figures: PNGs of finished steps")
    s.add_argument("file", nargs="?", help="suite file (default: paper-suite.yaml)")
    s.add_argument("--yes", action="store_true", help="run: let it change the cluster between steps and "
                                                      "remove leftovers")
    s.add_argument("--skip-selftest", action="store_true", help="run: do not run the self-test first")
    s.set_defaults(fn=cmd_suite)
    s = sub.add_parser("init", help="create a workspace: compose.yaml, .env (new secrets), management/, scenarios/")
    s.add_argument("dir", nargs="?", default=".", help="directory (default: the current one); never overwrites")
    s.set_defaults(fn=cmd_init)
    s = sub.add_parser("stack", help="management plane (docker compose in the workspace) + cluster: up | down")
    s.add_argument("action", choices=("up", "down"))
    s.add_argument("scenario", nargs="?", help="scenario YAML file whose cluster to create (or the counts below)")
    s.add_argument("--fog", type=int, help="FOG (default 1 without a scenario)")
    s.add_argument("--edge-per-fog", type=int, help="EDGE_PER_FOG (default 1)")
    s.add_argument("--cloud", type=int, help="CLOUD (default 1)")
    s.add_argument("--ram-budget-mb", type=int, help="RAM_BUDGET_MB (default 9000 with the counts)")
    s.add_argument("--cluster-name", help="k3d cluster name (default: the scenario's, else continuum)")
    s.add_argument("--no-cluster", action="store_true", help="the management plane only")
    s.add_argument("--yes", action="store_true", help="up: allow recreating a cluster that differs")
    s.set_defaults(fn=cmd_stack)

    def add(name, fn, help_):
        s = sub.add_parser(name, help=help_)
        s.add_argument("scenario", help="scenario YAML file")
        s.set_defaults(fn=fn)
        return s

    s = add("validate", cmd_validate, "validate the scenario (--live: also the QoS contract in Prometheus)")
    s.add_argument("--live", action="store_true", help="check that the deployed apps export the QoS contract")
    s.add_argument("--prometheus", default=os.environ.get("PROMETHEUS_URL", "http://localhost:9090"))
    s.add_argument("--window-s", type=int, default=120, help="look back this many seconds (default 120)")
    add("topology", cmd_topology, "preview nodes, domains, links and RAM (applies nothing)")
    add("plan", cmd_plan, "what the infra backend would change in the cluster (applies nothing)")
    s = add("verify", cmd_verify, "scripts/verify.sh (make verify) against the scenario's nodes, limits and design RTTs (read-only)")
    s.add_argument("--dry-run", action="store_true", help="print the command and its environment only")
    s = add("up", cmd_up, "cluster (if it differs, with --yes) + apps + agents")
    s.add_argument("--yes", action="store_true", help="allow creating / changing the cluster")
    s.add_argument("--dry-run", action="store_true", help="print and validate (kubectl --dry-run=client)")
    s.add_argument("--no-build", action="store_true", help="skip the image builds of the plug-ins")
    s.add_argument("--arm", help="agents of this arm (default: first arm that is not none)")
    s = add("down", cmd_down, "remove agents and apps (the cluster stays unless --cluster --yes)")
    s.add_argument("--cluster", action="store_true", help="also destroy the cluster")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s = add("run", cmd_run, "every arm x seed -> results/<scenario>-<arm>-s<seed>/")
    s.add_argument("--dry-run", action="store_true", help="print the steps, write no results")
    s.add_argument("--allow-dirty", action="store_true", help="run with uncommitted changes")
    s.add_argument("--resume", action="store_true", help="skip the runs that already finished "
                                                          "(an interrupted one is moved aside and run again)")
    s.add_argument("--post-s", type=int, default=60, help="recovery time after the load (s)")
    s.add_argument("--settle-s", type=int, default=30, help="idle time after resetting the apps (s)")
    s = sub.add_parser("infra", help="the cluster alone: up | down | plan | status | netem | topology "
                                     "(a scenario file, or the make counts --fog/--edge-per-fog/--cloud)")
    s.add_argument("action", choices=("up", "down", "plan", "status", "netem", "topology"))
    s.add_argument("scenario", nargs="?", help="scenario YAML file (or the counts below)")
    s.add_argument("--fog", type=int, help="FOG: number of fog nodes")
    s.add_argument("--edge-per-fog", type=int, help="EDGE_PER_FOG: edges under each fog")
    s.add_argument("--cloud", type=int, help="CLOUD: number of cloud nodes")
    s.add_argument("--ram-budget-mb", type=int, help="RAM_BUDGET_MB (default 9000 with the counts)")
    s.add_argument("--cluster-name", help="k3d cluster name (default: the scenario's, else continuum)")
    s.add_argument("--yes", action="store_true", help="up: allow recreating the cluster")
    s.add_argument("--dry-run", action="store_true", help="netem: only say which nodes miss their rules")
    s.set_defaults(fn=cmd_infra)
    s = add("report", cmd_report, "per-run QoS, migrations and cost, arms compared by seed (Wilcoxon)")
    s.add_argument("--prometheus", default=os.environ.get("PROMETHEUS_URL", "http://localhost:9090"))
    s.add_argument("--keep-stalled", action="store_true", help="keep runs during which the testbed stalled")
    images.add_parser(sub)
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    if args.verbose:
        proc.set_verbose()
    from macon import tools
    tools.add_to_path()          # pinned k3d / kubectl of `macon tools install` win
    if args.cmd == "images":
        return images.main_args(args)
    if args.cmd in NO_SCENARIO:
        try:
            return args.fn(args)
        except (RuntimeError, subprocess.CalledProcessError) as e:
            print(f"ABORTED: {e}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("\ninterrupted", file=sys.stderr)
            return 130
    try:
        sc = infra_scenario(args) if args.cmd == "infra" else load(args.scenario)
    except ScenarioError as e:
        print(f"invalid scenario: {e}", file=sys.stderr)
        return 2
    try:
        return args.fn(sc, args)
    except (RuntimeError, subprocess.CalledProcessError) as e:
        print(f"ABORTED: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
