"""macon: one scenario file -> topology preview, cluster, apps, agents, runs.

    python3 -m macon topology scenarios/example.yaml
"""
import argparse
import json
import os
import subprocess
import sys

from macon import runner, topology
from macon.scenario import ScenarioError, load


def cmd_topology(sc, args):
    tiers_changed, links_changed, custom = topology.overrides(sc)
    mv, counts_only = topology.make_vars(sc)
    print(f"scenario {sc['name']} ({sc['path']})")
    src = "design values from the scenario" if tiers_changed or custom else "tier profiles from infra/variables.tf"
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
    src = "design values from the scenario" if links_changed else "design values from infra/variables.tf"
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
    extra = sorted(topology.extra_env(sc))
    print("\nterraform: " + " ".join(f"{k}={v}" for k, v in mv.items())
          + ("" if counts_only else f" + {', '.join(extra)} (see `macon tfvars`)"))
    return 0


def cmd_tfvars(sc, args):
    env = topology.tf_env(sc)
    if args.format == "json":
        out = {"fog_count": int(env["TF_VAR_fog_count"]), "edges_per_fog": int(env["TF_VAR_edges_per_fog"]),
               "cloud_count": int(env["TF_VAR_cloud_count"]), "ram_budget_mb": int(env["TF_VAR_ram_budget_mb"])}
        for k in topology.EXTRA_TF_VARS:
            if k in env:
                out[k[len("TF_VAR_"):]] = json.loads(env[k])
        print(json.dumps(out, indent=1))
    else:
        for k, v in env.items():
            print(f"export {k}='{v}'")
    return 0


def cmd_plan(sc, args):
    """terraform plan of infra/ with the scenario's inputs (read-only)."""
    env = dict(os.environ)
    for k in topology.EXTRA_TF_VARS:
        env.pop(k, None)
    env.update(topology.tf_env(sc))
    infra = str(topology.REPO / "infra")
    subprocess.run(["terraform", f"-chdir={infra}", "init", "-input=false"], env=env, check=True,
                   stdout=subprocess.DEVNULL)
    return subprocess.run(["terraform", f"-chdir={infra}", "plan", "-input=false", "-no-color"], env=env).returncode


def cmd_verify(sc, args):
    """make verify with the scenario's counts and design values (read-only checks)."""
    mv, _ = topology.make_vars(sc)
    env = dict(os.environ)
    env.update(topology.verify_env(sc))
    argv = ["make", "verify"] + [f"{k}={v}" for k, v in mv.items()]
    print("$ " + " ".join(argv) + " (with DESIGN_LINKS_JSON / DESIGN_NODES_JSON from the scenario)")
    if args.dry_run:
        for k, v in topology.verify_env(sc).items():
            print(f"export {k}='{v}'")
        return 0
    return subprocess.run(argv, cwd=topology.REPO, env=env).returncode


def cmd_up(sc, args):
    runner.up(sc, yes=args.yes, dry_run=args.dry_run, build=not args.no_build, arm=args.arm)
    return 0


def cmd_down(sc, args):
    runner.down(sc, cluster=args.cluster, yes=args.yes, dry_run=args.dry_run)
    return 0


def cmd_run(sc, args):
    results = runner.run(sc, dry_run=args.dry_run, allow_dirty=args.allow_dirty,
                         post_s=args.post_s, settle_s=args.settle_s)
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


def parser():
    p = argparse.ArgumentParser(prog="macon", description="MACON testbed scenarios (docs/scenario.md)")
    sub = p.add_subparsers(dest="cmd", required=True)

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
    s = add("tfvars", cmd_tfvars, "print the Terraform inputs of infra/ for the scenario")
    s.add_argument("--format", choices=("env", "json"), default="env")
    add("plan", cmd_plan, "terraform plan of infra/ with the scenario's inputs (applies nothing)")
    s = add("verify", cmd_verify, "make verify against the scenario's nodes, limits and design RTTs (read-only)")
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
    s.add_argument("--post-s", type=int, default=60, help="recovery time after the load (s)")
    s.add_argument("--settle-s", type=int, default=30, help="idle time after resetting the apps (s)")
    s = add("report", cmd_report, "per-run QoS, migrations and cost, arms compared by seed (Wilcoxon)")
    s.add_argument("--prometheus", default=os.environ.get("PROMETHEUS_URL", "http://localhost:9090"))
    s.add_argument("--keep-stalled", action="store_true", help="keep runs during which the testbed stalled")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        sc = load(args.scenario)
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
