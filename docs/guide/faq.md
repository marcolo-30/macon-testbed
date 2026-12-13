# Frequently asked questions

Questions and answers, grouped by topic. Back to the [guide index](README.md).
If your problem is not here, see the Troubleshooting section of the main
[README](../../README.md#5-troubleshooting) or open an issue on
<https://github.com/marcolo-30/macon-testbed/issues>.

Contents: [Installing](#installing) · [Running](#running) ·
[Results](#results) · [Agents and policies](#agents-and-policies) ·
[My own app](#my-own-app)

## Installing

### WSL says "The command 'docker' could not be found in this WSL 2 distro"

Docker Desktop is not connected to your Linux distro. In Docker Desktop, open
*Settings → Resources → WSL Integration*, turn on your distro (for example
Ubuntu) and click *Apply & Restart*. Then open a new WSL terminal and run
`docker version`. Also check that the distro is WSL version 2: run
`wsl -l -v` in PowerShell. Details: main README, section "Windows (WSL 2)",
and [01-install.md](01-install.md).

### "Cannot connect to the Docker daemon"

Docker is installed but not running. Start Docker Desktop (Windows, macOS) or
the Docker service (Linux), then try again.

### How do I check that all the tools are installed?

Run `make preflight`. It checks the prerequisites. `make up` also runs it
first.

### Do I need Terraform?

No. Since v0.9 the `macon` command (Python) creates the emulated cluster and
deploys the apps; `make cluster-up`, `make apps-up` and the other `make`
targets call it. Terraform is used only by the optional AWS module in
`deploy/aws/` ([04-cloud.md](04-cloud.md), Part B). Install it only if you
want that.

### Where should I put the repo on Windows?

Inside the Linux file system of WSL, for example `~/macon-testbed`. Not under
`/mnt/c/...`: there, files are much slower and you can get permission errors.

### How much RAM and CPU do I need?

At least 4 CPU cores and 6 GB of free RAM. With 7 nodes the whole stack uses
about 3.5 GiB at rest, more under load. The nodes' memory limits add up to
12 GB, more than many laptops have. That is fine because they are ceilings,
not reservations, and an experiment loads only some nodes at a time.
`RAM_BUDGET_MB` is a safety check on the sum of those ceilings. See the table
in the [guide index](README.md#how-long-it-takes-and-what-it-needs).

## Running

### How long do things take?

- `make stack-up` with 7 nodes: 8-10 minutes (longer the first time, while
  images download).
- `make verify`: a few minutes.
- One run (one arm, one seed) of `byoa-hello`: about 13 minutes (measured).
  `macon run scenarios/byoa-hello.yaml` has 2 runs: about 25 minutes.
- A full comparison like `ub-4arms` (40 runs): about 9 hours, best overnight.

`python3 -m macon run <scenario> --dry-run` prints the steps without running
them.

### "port is already allocated"

Another program on your computer already uses one of the testbed's ports
(3000 Grafana, 9090 Prometheus, 4317/4318 OTLP, 5222/5280 ejabberd, 3100
Loki). Often it is an old copy of the testbed or another Grafana. Find it, for
example with `sudo ss -ltnp | grep :3000`, and stop it. Or change the port
mapping in `compose.yaml` (then use the new port in your browser).

### Grafana asks me to log in, or a tool gets "401 Unauthorized"

Log in with `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` from your
`.env` file. If you never changed them, the user is `admin` and the password
is `change-me`.

If that password does not work: Grafana saves the admin password the first
time it starts, in the volume `grafana-data`. Changing `.env` later does not
change it. Either log in with the password you had at first start, or reset
it with Grafana's own command:
`docker compose exec grafana grafana cli admin reset-admin-password <new-password>`.
Deleting the volumes (`make stack-nuke`) also resets it, but it deletes your
Prometheus history and XMPP accounts too.

### `make verify` fails the latency checks: links are much faster than the design

The netem rules that add latency were lost. They live inside the node
containers and disappear when Docker or the computer restarts. Run
`make netem-reapply` (with the same topology values as `make cluster-up`), then
`make verify` again. `make netem-reapply` stops without changing anything if
the plan would touch more than netem, so it cannot recreate your cluster by
mistake.

### `make verify` or `make cluster-up` wants to recreate my cluster

`make cluster-up`, `make verify`, `make netem-reapply` and `make topology` must
get the same topology values (`FOG`, `EDGE_PER_FOG`, `CLOUD`,
`RAM_BUDGET_MB`) that created the cluster. Otherwise `cluster-up` sees a
different number of nodes and plans to rebuild the cluster, and `verify`
checks the wrong number of nodes. The defaults are 1 fog, 1 edge per fog and 1 cloud, not the
7-node topology. Put your values once in `local.mk` (see the
[quick start](README.md#10-minute-quick-start)) so every command uses them.
`make show-config` prints the values `make` will use; `make cluster-plan`
shows what `cluster-up` would change, without applying anything: either
`no changes: the cluster matches the scenario`, or one line per change
starting with `  - ` (a line `  - recreate cluster continuum (...)` means the
node set differs).

### I had a cluster created by an older version (with Terraform)

Keep it. The first `make cluster-up` with the same `local.mk` values adopts it
without recreating it: the nodes, limits, labels and netem rules already match,
so it only rebuilds the `netprobe` image (it has no record of a build for that
cluster yet). This was checked on the maintainers' 7-node cluster. Run
`make cluster-plan` first if you want to see it. Afterwards the old
`infra/terraform.tfstate` is not used any more and can be deleted.

### `macon up` says "cluster change needed: re-run with --yes"

The live cluster does not match the scenario's topology (or there is no
cluster yet). `macon up` never changes the cluster without permission. Look at
the differences it prints. If you want the scenario's cluster, run
`python3 -m macon up <scenario> --yes` (it creates or recreates the cluster,
about 8-10 minutes). `python3 -m macon plan <scenario>` previews the change.

### `macon up` says "Docker network macon_default not found"

The management plane is not running. Run `make up` first. The cluster joins
the Docker network that `make up` creates.

### kubectl stopped working after I recreated the cluster

The kubeconfig (`infra/.generated/kubeconfig-continuum.yaml`) is written anew
every time the cluster is created: same path, new credentials and port. Any
old copy of it no longer works. Point `KUBECONFIG` at the file again:

```bash
export KUBECONFIG=$PWD/infra/.generated/kubeconfig-continuum.yaml
```

Do not copy the file elsewhere, and do not share it: it holds the cluster's
admin credentials.

### `macon run` refuses to start: "uncommitted changes"

`macon run` writes the git commit (SHA) into each run's manifest, so every
result can be traced to the exact code. With uncommitted changes that link
would be wrong, so it stops. Commit your changes first (`git status` shows
them). For a quick test only, add `--allow-dirty`; the manifest then records
that the tree was dirty. Your `.env`, `local.mk` and `results/` are ignored by
git and do not count.

### `macon run` refuses to start: "results already exist"

`macon run` never overwrites results. Each run writes to
`results/<scenario>-<arm>-s<seed>/`, and one of these folders already exists.
Move the old folders somewhere else (for example `results/old/`), or give
your scenario a new `name:`.

### My laptop went to sleep during a run. `macon report` says "testbed stalled"

When the computer sleeps, every node stops and the load is delayed, so the
run does not measure the policy. `macon report` detects this from the network
probes and drops that seed from every arm (`--keep-stalled` keeps it). Run
that seed again. Before long experiments: plug the laptop in, and turn off
sleep and hibernation in the power settings (on Windows, also check the
settings "on battery"). The published `ub-4arms` result had exactly this
problem in seed 12 (`docs/results/ub-4arms/README.md`).

### How do I stop the testbed?

- `make stack-down`: stops everything and keeps your data (volumes).
- `python3 -m macon down <scenario>`: removes only the scenario's apps and
  agents; the cluster stays.
- `make stack-nuke`: deletes everything, volumes included. It asks you to type
  `yes`. You lose the Prometheus history and the XMPP accounts.

## Results

### Where are my results?

In `results/` in the repo root:

- `results/<scenario>-<arm>-s<seed>/`: one folder per run, with
  `manifest.json` (run id, arm, seed, policy, git SHA, times, health), a copy
  of the scenario, the load logs and the agents' events
  (`agent-<x>/events.jsonl`).
- `results/<scenario>-report/`: written by `macon report` (`summary.md`,
  `runs.csv`, `runs.json`).

`results/` is ignored by git. It is your most important data: back it up.
`macon report` reads the numbers back from Prometheus, so keep the
Prometheus data too (`make snapshot RUN=<name>`, `make backup`). See
[docs/persistence.md](../persistence.md).

### Where are the published results?

In `docs/results/`, in git:

- [`docs/results/ub-4arms/`](../results/ub-4arms/README.md): the v0.7
  comparison of four arms (no agent, static cloud, reactive, proactive), 10
  seeds, with figures.
- [`docs/results/two-apps/`](../results/two-apps/README.md): one agent
  managing two apps, before and after the dwell / revisit fix.

The results of the older setups (v0.4-v0.6) are in tables in the main
README, section 4.

### Why is one seed not enough?

Two runs with the same settings can differ by 10-20 % (the computer is doing
other things too). One seed can show that the mechanism works, but not that
one arm is really better. The report uses a paired Wilcoxon test: with 5
seeds, even if one arm wins every time, the two-sided p-value cannot go below
0.0625; you need at least 6 seeds to reach p < 0.05. The published results use
10 seeds. Use the same seeds for every arm (paired seeds), so each arm sees
the same load.

### Why does the QoS stay low after the load drops?

While a node is overloaded, requests wait in a queue. When the load drops,
the node first has to serve that backlog, and those late requests still count
as outside the SLO. The QoS is also computed over the last 30 seconds, so it
takes a while to recover. So QoS recovers some time after the load goes down,
not at once. This is also why acting early (the proactive policy) helps.

### What does "cost" mean in the report?

It is the CPU used, weighted by tier: core-seconds on each tier times a price
(edge 1, fog 2, cloud 4). The cloud gives the best QoS but costs the most; the
point of the agents is a good QoS at a lower cost. See *Cost* in the
[glossary](glossary.md).

## Agents and policies

### Which policies are there?

`passive` (never moves), `reactive` (moves after the QoS drops below 0.8) and
`proactive` (moves when a model predicts the QoS will drop within 30 s). Older
ones are in `agent/policies/legacy/` and are used as `legacy/<name>`. See
[agent/README.md](../../agent/README.md) and
[03-customize.md](03-customize.md).

### How do I see what the agents decided?

In Grafana, dashboard `Continuum / Scenario run` (placement and decisions per
run) and `Continuum / MAS (multi-agent)` (migrations and the messages between
agents, each with a plain sentence). In files:
`results/<run-id>/agent-<x>/events.jsonl` and `agent.log`.

### Why did a component move back and forth?

A component must stay at least `min_dwell_s` (60 s) on a node after it is
Ready there, and it may not return within `revisit_s` (300 s) to a node it
just left, except its home. These rules stop most ping-pong. If you set them
lower in your policy params, moves can bounce again. The story of this fix is
in [`docs/results/two-apps/`](../results/two-apps/README.md).

### Does the agent add replicas?

No. MACON moves components; it does not copy them. A move recreates the pod on
the target node, so the component pauses while the new pod starts (no live
migration).

### Can I run MACON on real machines, or in a cloud?

Yes, see [04-cloud.md](04-cloud.md). Part A uses a Kubernetes cluster you
already have (for example k3s on Raspberry Pis): the scenario gets an `infra:`
block with `backend: existing`, and MACON labels the nodes and adds its
measurement layer, without CPU limits (real hardware). Part B creates a whole
continuum on AWS with the Terraform module in `deploy/aws/`. Both paths are
new and have not been run on real machines by the maintainers yet (the AWS
module was only checked offline), so expect to debug the first run.

## My own app

### What does my application need so the agents can manage it?

It must publish the QoS contract through OpenTelemetry: `app_qos` (0 to 1)
from the entry component, plus `app_arrivals_total` and
`app_stage_duration_seconds` for the `reactive` and `proactive` policies. In
Python, the SDK in `apps/sdk/python/` does it for you. Other languages use
their own OpenTelemetry SDK. See [apps/sdk/README.md](../../apps/sdk/README.md)
and [docs/bring-your-own-app.md](../bring-your-own-app.md).

### How do I check my app follows the contract?

```bash
python3 -m macon validate scenarios/<yours>.yaml           # offline: the file and the spec
python3 -m macon validate scenarios/<yours>.yaml --live    # in Prometheus, during or right after a load
```

`--live` prints PASS / WARN / FAIL per series. Counters only appear after the
first request, so run it while there is load.

### Do I need to publish my image somewhere?

No. Use `build:` in the spec and `macon up` builds the image and copies it
into the cluster. If you use a published image, pin it by digest
(`image@sha256:...`); a plain tag only gives a warning.

### My app got a bigger node but did not get faster

Node limits are CPU quotas. A single Python process uses at most one core, so
it gains nothing from a 4-core node. Start several worker processes or threads
so the component can use more than one core
([docs/bring-your-own-app.md](../bring-your-own-app.md), "What to expect").

### Where do I start?

Copy the templates `scenarios/templates/byoa.yaml` and
`scenarios/templates/app-spec.yaml`, and look at the worked example
`apps/examples/hello` with `scenarios/byoa-hello.yaml`. The steps are in
[03-customize.md](03-customize.md).
