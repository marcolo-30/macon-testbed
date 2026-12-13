# Beginner's guide to the MACON testbed

## Who this guide is for

This guide is for you if you want to run MACON experiments but have never used
Docker, Kubernetes or SPADE. You do not need to know them. The guide
explains each step in plain words. When a word is new, look it up in the
[glossary](glossary.md).

You need a computer with Linux, macOS or Windows with WSL 2. You also need some
patience for the first install.

## What you will be able to do

When you finish the guide you will be able to:

- install the tools and bring up the whole testbed on your own computer;
- check that it works (`make verify`);
- run a small experiment: an application gets overloaded, and a MACON agent
  moves part of it to another node;
- read the results, in Grafana and in the `results/` folder;
- write your own scenario, use your own application and write your own policy;
- run the same experiments on real machines (your own cluster or AWS).

## Reading order

Read the files in this order. Each one builds on the one before.

| File | What it covers |
|---|---|
| [01-install.md](01-install.md) | What the testbed is, and how to install the tools it needs. |
| [02-first-run.md](02-first-run.md) | Bring the testbed up, check it, tour Grafana, run your first experiment with `scenarios/byoa-hello.yaml`, read the results, stop and clean up. |
| [03-customize.md](03-customize.md) | Change the experiment: scenario files, node and link profiles, loads, your own app, the policies, and how to write a policy. |
| [04-cloud.md](04-cloud.md) | Run on real machines: your own Kubernetes cluster (for example k3s on Raspberry Pis) or a continuum on AWS (`deploy/aws/`, not run by the maintainers). |
| [glossary.md](glossary.md) | Short definitions of every term the docs use. |
| [faq.md](faq.md) | Common questions and problems, with answers. |

## 10-minute quick start

This is the shortest path. It assumes the tools from
[01-install.md](01-install.md) are already installed. The commands take about
10 minutes of typing and reading. The machine needs more time than that (see
the next section).

```bash
# 1. Get the code
git clone https://github.com/marcolo-30/macon-testbed.git
cd macon-testbed
pip install -r macon/requirements.txt

# 2. Settings: copy the example and change every "change-me" password
cp .env.example .env

# 3. Bring up everything with 7 nodes (management plane, cluster, apps)
make stack-up FOG=2 EDGE_PER_FOG=2 CLOUD=1 RAM_BUDGET_MB=13000

# 4. Check it (use the same values as in step 3)
make verify FOG=2 EDGE_PER_FOG=2 CLOUD=1 RAM_BUDGET_MB=13000

# 5. Deploy, run and report the first experiment
python3 -m macon up     scenarios/byoa-hello.yaml
python3 -m macon run    scenarios/byoa-hello.yaml
python3 -m macon report scenarios/byoa-hello.yaml
```

Then open Grafana at <http://localhost:3000>. Log in with
`GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` from your `.env`. Open the
dashboard `Continuum / Scenario run` to watch the QoS, the load and where each
component runs.

Tips:

- To avoid typing the topology every time, put it in a file called `local.mk`
  in the repo root (it is ignored by git):

  ```make
  FOG := 2
  EDGE_PER_FOG := 2
  CLOUD := 1
  RAM_BUDGET_MB := 13000
  ```

  Then plain `make stack-up` and `make verify` use those values.
- `make verify` must print no FAIL before you run an experiment.
- `macon run` refuses to start if you have uncommitted changes in git. Commit
  them first (see [faq.md](faq.md)).
- To stop everything and keep your data: `make stack-down`.

[02-first-run.md](02-first-run.md) explains each of these steps in detail.

## How long it takes and what it needs

| Step | Time (about) |
|---|---|
| Installing the tools ([01-install.md](01-install.md)) | 30-60 min, once |
| `make stack-up` with 7 nodes | 8-10 min (longer the first time, while images download) |
| `make verify` | about 2 min (it waits for metrics and latency samples) |
| `macon up` the first time (builds the images of the app and the agent) | a few minutes |
| One run of `byoa-hello` (one arm, one seed, `ramp-burst` load) | about 13 min (measured) |
| `macon run scenarios/byoa-hello.yaml` (2 arms x 1 seed) | about 25 min |
| A full comparison like `ub-4arms` (4 arms x 10 seeds = 40 runs) | about 9 hours |

Resources:

- CPU: 4 cores or more. The published results used a 16-core machine.
- RAM: 6 GB free at least. With 7 nodes the whole stack uses about 3.5 GiB at
  rest, and more under load. The memory limits of the nodes add up to 12 GB,
  but they are ceilings, not reservations.
- Disk: several GB for the container images (the agent image alone is about
  900 MB).
- Free ports: 3000, 4317, 4318, 5222, 5280, 9090.
- Keep the computer awake and plugged in during experiments. If it sleeps, the
  run becomes invalid (see "stall" in the [glossary](glossary.md)).

## Where to get help

1. [faq.md](faq.md): the most common problems and their fixes.
2. The Troubleshooting section and the Known limitations list in the main
   [README](../../README.md).
3. The detailed docs: [docs/scenario.md](../scenario.md) (scenario files),
   [agent/README.md](../../agent/README.md) (the agent and its policies),
   [docs/bring-your-own-app.md](../bring-your-own-app.md) and
   [apps/sdk/README.md](../../apps/sdk/README.md) (your own app),
   [ml/README.md](../../ml/README.md) (the proactive policy's model).
4. The GitHub issues of the repo:
   <https://github.com/marcolo-30/macon-testbed/issues>. Say what you ran, paste
   the last lines of the output, and attach the output of `make status`.
