# Running the paper's experiments with your application

This guide takes you from an empty server to the full set of results for the
paper, with **your** application. Follow the steps in order. Every step says
what you should see; every check the tools print says what to do when it is
not what you should see. You should not need anyone's help: if something is
not covered here, it is a gap in this guide (step 10 says how to report it).

What you will do:

| Step | What | Your time | Machine time |
|---|---|---|---|
| 1 | Prepare the server | 30 min | |
| 2 | Install the testbed | 10 min | 15 min |
| 3 | Self-test: is the testbed working? | 5 min | 20 min |
| 4 | Make your application ready | 1-3 h (once) | |
| 5 | Write the suite file | 10 min | |
| 6 | Run the suite | 5 min | about 30 h |
| 7 | Follow the progress | a few minutes a day | |
| 8 | Read the checks | 15 min | |
| 9 | Send the results | 10 min | |

The results you get should follow the same pattern as the reference results in
[reference-results.md](reference-results.md). Read that page once before you
start: it shows what each experiment measures and what a correct run looks like.

### Names you will see

| Name | What it is |
|---|---|
| `chain` | The **example application** that ships with the testbed: three services in a chain, `gateway` -> `logic` -> `store` (spec `apps/ubench/examples/chain-3.yaml`, type `ubench`). `logic` burns 30 ms of CPU per request and is the component the agents move. The self-test uses it, the suite template starts with it, and the reference results were made with it. |
| `hello` | A second example app, of the same kind as yours (`type: container`, two components `front` -> `back`). Look at it when you write your own spec (section 4.3). |
| `myapp` | **A placeholder for your application.** Wherever this guide writes `myapp`, use your app's name (lowercase, digits and `-`, at most 16 characters). |
| `paper` | The name of the suite (field `name` of `paper-suite.yaml`): the prefix of every scenario and result of the suite. |
| `selftest` | The scenario of the self-test (`scenarios/selftest.yaml`, app `chain`). |
| `myapp-b`, `myapp-c` | Extra instances of your app that the suite creates by itself: the `ablation` step runs `myapp` (starts on `edge-1`) and `myapp-b` (starts on `edge-2`) in the same domain; `scale` adds `myapp-c` in a third domain. You do not write them. |
| `edge-1` ... `edge-4`, `fog-1`, `fog-2`, `cloud-1` | The emulated nodes. `edge-1`, `edge-2` hang from `fog-1`; `edge-3`, `edge-4` from `fog-2`. Edge 1 core, fog 2, cloud 4. |
| `d1`, `d2` | The two domains: d1 = `fog-1` and its edges, d2 = `fog-2` and its edges. Your app lives in d1. |
| `agent-d1`, `agent-d2`, `agent-cloud-1` | The agents (one per domain, plus one that offers the cloud node). They run as pods. |

**Arms** (the variants compared in each experiment, on the same loads):

| Arm | Meaning |
|---|---|
| `none` | no agents: the app stays where it starts (the floor) |
| `cloud` | no agents, the migrable component placed on `cloud-1` from the start (the QoS ceiling, the most expensive) |
| `reactive` | agents that migrate after the QoS falls below 0.8 |
| `proactive` | agents that migrate when a trained model predicts a QoS breach within 30 s |
| `reactive-isolated`, `proactive-isolated` | the same agents, but without Contract Net: an agent may use only its own domain |
| `reactive-central` | one single agent that sees and uses every node, without negotiation |

**Files the suite writes** (all inside your workspace, `~/macon-ws`):

| Path | What |
|---|---|
| `scenarios/paper/paper-<step>.yaml` | the scenario of each step (generated; do not edit) |
| `scenarios/paper/myapp-edge-2.yaml` | a copy of your spec that starts on `edge-2` (for `myapp-b`) |
| `results/paper-<step>-<arm>-s<seed>/` | one run, e.g. `results/paper-four-arms-reactive-s3/` |
| `results/paper-<step>-report/` | the step's report: `summary.md`, `runs.csv` |
| `results/ml/myapp-h30.csv` | the training data of the predictor |
| `models/tree-myapp-h30.pkl` | the trained predictor (used by the `proactive` arms) |

---

## 1. Prepare the server

### What the server needs

| | Minimum | Recommended | Why |
|---|---|---|---|
| OS | Linux x86_64 (Ubuntu 22.04 / 24.04 tested) | same | k3d runs every node as a Docker container |
| CPU | 8 cores | 16 or more | the 7 emulated nodes have fixed quotas (edge 1 core, fog 2, cloud 4); spare cores keep other work from disturbing them |
| RAM | 16 GB | 32 GB | the node memory ceilings add up to about 13 GB (18 GB with the optional `scale` step) |
| Disk | 30 GB free | 60 GB | images, Prometheus data, results |
| Network | internet access during install and the first run | | images and Python packages are downloaded |

The emulated nodes keep the same CPU and memory quotas on any server, so a
bigger server does not make your application faster. It makes the results less
noisy: nothing else competes with the nodes for the host's CPU.

### Software

On Ubuntu you can skip this: the install script of section 2 (`macon setup`)
installs Docker too. The commands below are the manual way.

```bash
# Docker Engine + compose plugin (https://docs.docker.com/engine/install/ubuntu/), then:
sudo usermod -aG docker $USER      # log out and in again, so `docker` works without sudo
docker run --rm hello-world        # must print "Hello from Docker!"

# Python 3.10 or newer, venv and tmux
sudo apt-get install -y python3-venv tmux curl
```

**What you should see:** `docker version` and `python3 --version` (3.10+) print a
version. k3d, kubectl and docker buildx come in section 2 (`macon setup`).

### Keep the server awake and quiet

The suite runs for about 30 hours. A run is invalid if the host stalls during
it (sleep, suspend, heavy backups); the tools detect this and drop that seed
from every arm, and too many dropped seeds stop the suite.

- Servers usually never sleep. On a desktop or laptop, disable suspend:
  `sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target`.
- Do not run other heavy jobs on the server while the suite runs.

**If it fails:** `permission denied ... docker.sock` means you did not log out and
in after `usermod`. `k3d: command not found`: `macon setup` installs it (section 2).

---

## 2. Install the testbed

One command installs everything. It checks Python (3.10+) and installs its venv
package if missing (`python3.X-venv`), creates `~/macon-venv`, installs macon from
TestPyPI, and then runs `macon setup`, which checks the machine and installs what
is missing: Docker Engine + compose v2 (and adds you to the `docker` group), k3d,
kubectl and docker buildx (tested versions). It asks for your sudo password only
when it installs a system package:

```bash
curl -fsSL https://raw.githubusercontent.com/marcolo-30/macon-testbed/main/scripts/install.sh | bash
```

**What you should see:** `[1/3]`, `[2/3]`, `[3/3]`, then `macon doctor` ending with
`0 FAIL`. If it says **log out and in again**, do it (or run `newgrp docker`): docker
works without sudo only after that. Run `macon setup` again whenever `macon doctor`
reports something missing. The same by hand, if you prefer:

```bash
sudo apt-get install -y python3-venv      # Ubuntu / Debian: venv is a separate package
python3 -m venv ~/macon-venv
~/macon-venv/bin/pip install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ \
    macon-testbed==0.10.5
~/macon-venv/bin/macon setup              # shows what it would install, asks, installs
```

Then:

```bash
source ~/macon-venv/bin/activate          # do this in every new terminal
macon --version                           # macon-testbed 0.10.5
macon init ~/macon-ws                     # your workspace: compose.yaml, .env (new secrets), scenarios/
cd ~/macon-ws                             # run every macon command from here
macon doctor
```

**What you should see:** `macon doctor` ends with `0 FAIL, ... WARN: ready`.
A WARN is fine if you understand it (it prints a hint).

Start the testbed (management plane, then the emulated cluster):

```bash
macon stack up                            # about 10 min the first time (downloads images)
```

**What you should see:** it ends without `ABORTED`, and `docker ps` shows the
containers `macon-ejabberd-1`, `macon-prometheus-1`, `macon-grafana-1`,
`macon-otel-collector-1` and the k3d nodes `k3d-continuum-agent-0` ... `-6`.

Grafana is at `http://<server>:3000` (user `admin`, password `GRAFANA_ADMIN_PASSWORD`
in `~/macon-ws/.env`). If the server has no browser, use an SSH tunnel:
`ssh -L 3000:localhost:3000 <server>` and open `http://localhost:3000` on your computer.

**If it fails:** `port is already allocated`: another program uses port 3000,
4317, 5222 or 9090 (`macon doctor` names it). Anything else: section 10.

---

## 3. Self-test: is the testbed working?

```bash
macon selftest --clean
```

It checks, in order, everything that has gone wrong in earlier experiments,
and then makes **one real run** (about 15 minutes) with the example app `chain`
(scenario `scenarios/selftest.yaml`, arm `reactive`, seed 1): the load
overloads `edge-1`, and the agents must move `logic` away and back.

| Phase | Checks |
|---|---|
| 1. prerequisites | `macon doctor` |
| 2. repository | (installed package: nothing to check) |
| 3. management plane | Prometheus, ejabberd and the OTel Collector answer |
| 4. cluster | the cluster matches the scenario: nodes Ready, CPU and memory limits, network latency rules |
| 5. leftovers | apps or agents of other runs still deployed, load jobs still running, crashing pods |
| 6. node memory | no node close to its memory ceiling |
| 7. agent image | (installed package: skipped) |
| 8. smoke run | one run with agents: finished, no stall, every agent alive, at least one migration, report written |

`--clean` lets it fix what it can (bring the cluster to the expected shape,
remove leftovers); it asks before each fix. Without `--clean` it only reports.

The smoke run leaves `results/selftest-reactive-s1/` and `results/selftest-report/`
(kept for you to look at; the next self-test replaces them) and removes the
`chain` app from the cluster when it ends (`--keep` leaves it running).

**What you should see** (the end of the output):

```text
== 8. smoke run
...
PASS  selftest-reactive-s1: ok, no stall, agents alive, migrated
PASS  report written (/home/you/macon-ws/results/selftest-report/summary.md)

0 FAIL, 0 WARN: the testbed works
```

**If it fails:** every FAIL line ends with `->` and what to do. Fix that and run
`macon selftest --clean` again. Do not go on until it says `the testbed works`.
`macon selftest --quick` repeats the checks without the 15-minute run.

---

## 4. Make your application ready

The agents can manage any containerised application that reports its QoS in a
standard way. This is the only part that needs work on your side, once.
The detailed reference is [bring-your-own-app.md](bring-your-own-app.md);
here is the checklist.

### 4.1 Export the QoS contract

Every component sends a few OpenTelemetry metrics. The entry component (the one
that receives the requests) must export `app_qos` (0..1) and
`app_arrivals_total`; every component should export `app_stage_duration_seconds`
and, if migrable, `app_offered_cores`. In Python, copy the small SDK into your
app and wrap each request. The SDK ships with the package; this prints where:

```bash
python3 -c "import macon.paths as p; print(p.resource('apps', 'sdk'))"
# copy python/macon_app.py and python/qoswindow.py into your app; install python/requirements.txt
```

```python

import macon_app as macon
with macon.request() as req:      # measures the request, updates app_qos
    ...                           # your work
```

Other languages: section 3 of the SDK's `README.md` (same folder) lists the
exact metric names, units and attributes.

### 4.2 Requirements for the paper's experiments

- **One migrable component** (`migrable: true`) that does real CPU work per
  request. The agents move it when its node is overloaded.
- It must **start on an edge node** (`tier: edge` or `node: edge-1`): the
  experiments overload the edge and measure whether the agents rescue the app.
- It must be allowed on every tier: `tiers: [edge, fog, cloud]`.
- A **load endpoint** (`load: {path: ..., method: ...}`) that k6 can call many
  times per second.
- Image: either a local `build` (a directory with a Dockerfile inside your
  workspace, e.g. `apps/myapp/`) or an `image` pinned by digest in a registry
  the server can pull from.
- The application must survive a restart of the migrable component. A
  migration recreates its pod; if it keeps state, declare `state_mib` and
  restore the state on start.

### 4.3 Write the spec

```bash
mkdir -p apps/myapp
cp scenarios/templates/app-spec.yaml apps/myapp/spec.yaml    # then edit it
```

A complete, working example with two components (its spec, Dockerfile and
Python code using the SDK) ships with the package:
`python3 -c "import macon.paths as p; print(p.resource('apps', 'examples'))"`
(files `hello.yaml` and `hello/`). Put your own app in the workspace, e.g.
`apps/myapp/Dockerfile` with `build: {context: apps/myapp}` in the spec: paths
in the spec are relative to the workspace.

You do not need to test the contract by hand: the first step of the suite
(`smoke`) runs your application under load and checks the contract
automatically (`macon validate --live`), and stops with a clear message if a
metric is missing.

---

## 5. Write the suite file

```bash
macon suite init paper-suite.yaml        # copies the template
```

The template comes with the example app `chain` (the app of the reference
results). Replace the `app` block with yours (here `myapp`: use your app's
name); nothing else needs editing:

```yaml
name: paper
app:
  name: myapp                          # lowercase, digits, '-', at most 16 characters
  type: container
  spec: apps/myapp/spec.yaml
  qos: {kind: simple, slo_ms: 300}     # a request slower than 300 ms counts as bad
  load: {profile: ramp-burst, scale: 1.0}
seeds: 10
steps: [smoke, data, train, four-arms, ablation, hetero]
```

- `qos`: `simple` = fraction of requests within `slo_ms`; `graded` adds a
  tolerance `tau_ms` (partial credit up to `slo_ms + tau_ms`). Choose an
  `slo_ms` that your app meets easily when it is not overloaded.
- `load.scale`: multiplies the request rate of the profile. The smoke step
  tells you if the load is too light (nothing to fix) or too heavy (nothing
  can fix it); change `scale` then.
- `seeds`: keep 10 (fewer than 6 can never give p < 0.05).
- `steps`: add `scale` at the end for the three-domain experiment
  (needs about 18 GB of RAM for Docker); its topology is still being decided,
  so run it last.

Optional warm-up (30 minutes): before switching to your app, run only the
`smoke` step with the example `chain` (`steps: [smoke]`, `name: warmup`). Its
checks should all PASS, as in the reference results; then you know that any
problem later comes from your app, not from the server.

Then see what will run:

```bash
macon suite plan paper-suite.yaml
```

**What you should see** (times depend on the load profile):

```text
suite paper: app myapp (apps/myapp/spec.yaml), 10 paired seeds; scenarios in /home/you/macon-ws/scenarios/paper
step        runs     time  done  what
smoke          2   26 min  no    1 seed, none + reactive: does the load stress the app and does the agent react?
data          10    2.2 h  no    runs without agents: training data for the breach predictor
train          -   ~5 min  no    dataset + decision tree (proactive policy)
four-arms     40    8.6 h  no    none / cloud / reactive / proactive (RQ1, RQ2, RQ4)
ablation      60   12.9 h  no    two instances in one domain: cooperation vs isolation vs one central agent (RQ5)
hetero        20    4.3 h  no    heterogeneous nodes and links, none / reactive (RQ1)
total about 28.5 h (plus a few minutes of `macon up` when the topology changes)
```

`plan` also writes the scenarios into `scenarios/paper/` and validates them.
Do not edit those files; edit `paper-suite.yaml` and run `plan` again.

---

## 6. Run the suite

Run it inside `tmux`, so it keeps going when you close the SSH session:

```bash
tmux new -s macon
source ~/macon-venv/bin/activate && cd ~/macon-ws
macon suite run paper-suite.yaml --yes 2>&1 | tee -a suite.log
# detach: Ctrl-b then d      re-attach later: tmux attach -t macon
```

`--yes` lets the suite change the cluster between steps (the `hetero` step
changes node quotas and links) and remove leftovers. It never touches
anything outside the testbed.

What happens:

1. A quick self-test (phases 1-7 of step 3). It stops here if anything FAILs.
2. For each step: `macon up` (cluster, apps, agents), every run of the step,
   `macon report`, and the step's **checks** (section 8).
3. After `smoke`, the QoS contract of your app is checked.
4. After `data`, the breach predictor is trained (`train`).
5. If a check FAILs, the suite **stops** and prints what to change.

**Stops and restarts are safe.** Run exactly the same command again after a
stop, a reboot or a fix: finished runs are kept and skipped, and a run that
was interrupted halfway is moved aside (`<run>.interrupted-<time>`) and run
again.

---

## 7. Follow the progress

```bash
macon suite status paper-suite.yaml      # which steps are done and their checks
tail -f ~/macon-ws/suite.log             # the live log
ls ~/macon-ws/results/ | wc -l           # runs so far
```

**What you should see** in `status` while it runs:

```text
suite paper (/home/you/macon-ws/paper-suite.yaml)
smoke      done, checks PASS
data       done, checks PASS
train      done, checks PASS
four-arms  not finished (17 run(s) so far)
ablation   not finished
hetero     not finished
```

In Grafana, the dashboard **Continuum / Scenario run** shows the run in
progress: the QoS of each app, the load, where each component is, and the
agents' decisions as readable sentences.

---

## 8. Read the checks

After each step the suite prints checks like these (the full reference output
is in [reference-results.md](reference-results.md#the-checks-on-these-results)):

```text
--- checks: four-arms
PASS  all 4 arm(s) have at least 8 of 10 valid seeds
PASS  the load stresses the app: without agents QoS < 0.8 for 360 s, mean QoS 0.58
PASS  reactive vs none: mean QoS +0.283 (median of pairs), better in 9/9 seeds, p = 0.00391 [reference: +0.283, 9/9]
```

| Level | Meaning | What to do |
|---|---|---|
| **PASS** | the step is valid and follows the reference pattern | nothing |
| **WARN** | the step is valid, but a result differs from the reference pattern | go on; note it for the paper (section 9 sends it anyway) |
| **FAIL** | the step is not valid: its numbers cannot be used | the suite stops; follow the `->` hint, then run the same command again |

The checks, step by step:

| Step | Check | FAIL / WARN means | Fix |
|---|---|---|---|
| every step | at least 80 % of the seeds valid in every arm | the host stalled during several runs | keep the server awake and idle (section 1); delete the stalled runs' directories (`results/<run>`) and run again |
| smoke, data, four-arms, hetero | without agents, QoS < 0.8 for at least 30 s | the load is too light: there is nothing to fix | raise `load.scale` (e.g. 1.5), delete `results/paper-*`, run again |
| same | without agents the mean QoS is not below 0.15 (WARN) | the load is so heavy that no node can carry it | lower `load.scale` |
| every agent step | agents started, at least one migration | the agents did not run or never acted | `macon selftest`; check `migrable: true` in the spec; read `results/<run>/agent-d1/agent.log` |
| smoke | the QoS contract (`app_qos`, labels, counters) | the app does not export what the agents need | section 4.1; delete `results/paper-smoke-*`, run again |
| train | at least 500 samples; 5-80 % of them before a breach (WARN) | too little data, or breaches too rare or too common | more seeds, or adjust `load.scale` |
| train | tree F1 >= 0.6 and >= 50 % of breaches predicted early (WARN) | the predictor is weak for this app | go on; the proactive arm will behave like reactive (worth a sentence in the paper) |
| four-arms | reactive > none, proactive > reactive, cloud > reactive in >= 80 % of the seeds (WARN) | the result differs from the reference | go on; look at those runs in Grafana |
| ablation | the cooperative agents used Contract Net | the two instances never competed for a node | raise `load.scale` |
| ablation | cooperative > isolated (WARN); central within 0.03 of cooperative (WARN) | different from the reference | go on |

To check again later without running anything: `macon suite check paper-suite.yaml`.

---

## 9. Send the results

When `macon suite run` prints `suite finished`:

```bash
cd ~/macon-ws
macon suite status paper-suite.yaml > suite-status.txt
macon suite check  paper-suite.yaml > suite-checks.txt
pip install matplotlib && macon suite figures paper-suite.yaml    # PNGs into results/paper-figures/
macon --version > versions.txt; docker version >> versions.txt; k3d version >> versions.txt
nproc >> versions.txt; free -g >> versions.txt; pip freeze > pip-freeze.txt

tar czf macon-paper-results-$(hostname)-$(date +%F).tgz \
    results/ models/ scenarios/paper/ paper-suite.yaml apps/myapp/spec.yaml \
    suite.log suite-status.txt suite-checks.txt versions.txt pip-freeze.txt
```

Send that file. It holds everything needed to write the paper and to check
every number. **Do not include** `.env` (passwords) or `infra/.generated/`
(cluster credentials); the command above does not.

---

## 10. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `ensurepip is not available` / `apt install python3.X-venv` when creating the venv | `sudo apt install -y python3.X-venv` (X = your Python minor version), or use the install script (section 2), which does it |
| A command failed and shows only its last lines (`macon -v` shows everything) | macon keeps the output of docker, k3d and compose quiet. Run the same command again as `macon -v <command> ...` to see all of it |
| `docker buildx missing` (doctor) or `DEPRECATED: The legacy builder` | `macon setup` |
| Something is missing (`macon doctor` FAILs) | `macon setup`: it installs what it can and says what it cannot |
| Is it stuck? | In another terminal: `cd ~/macon-ws && source ~/macon-venv/bin/activate && macon status`. It shows the nodes, the load job (how long it has run, k6's last line), pods that cannot start and the latest run |
| `ErrImageNeverPull` on a pod (netprobe, your app) | The disk got nearly full and the node deleted an imported image. `macon selftest --clean` imports it again; then free space (`macon doctor` shows it) |
| A long step seems stuck | Long steps show a bar (load, settling, recovery: `41%  4m19s / 10m31s`) or a counter with the usual duration (`k3d cluster create  1m12s (usually 1-3 min)`). Over the usual time by a lot: Ctrl+C and re-run with `macon -v` to see the commands' output |
| `ABORTED: cluster change needed: re-run with --yes` | Use `macon suite run ... --yes`, or `macon selftest --clean` |
| `leftovers of earlier runs or other scenarios` | Something else is deployed in the cluster: `macon selftest --clean` lists and removes it |
| `rollout failed: timed out waiting for the condition` | A node is out of memory (usually leftovers) or your image does not start: `macon selftest --quick`, then `kubectl get pods -A -o wide` (kubeconfig: `export KUBECONFIG=~/macon-ws/infra/.generated/kubeconfig-continuum.yaml`) |
| `ErrImageNeverPull` / `ImagePullBackOff` on your app | The image was not built or cannot be pulled: check `build` / `image` in your spec; `macon up scenarios/paper/paper-smoke.yaml --yes` builds and imports local images |
| `agents failed in <run>` (the suite stops) | An agent pod crashed. `results/<run>/agent-*/agent.log` says why. Delete that run's directory and run again |
| The latency checks fail after a reboot | Docker restarted and the network rules were lost: `macon selftest --clean` re-applies them |
| A step's checks FAIL with too few valid seeds | The host stalled (sleep, other jobs). Make the server idle, delete the stalled runs (`grep -l '"ok": false' results/*/manifest.json`), run again |
| Everything is broken | `macon stack down`, `macon stack up`, `macon selftest --clean`, then `macon suite run ... --yes` (finished runs are kept) |

Something not covered here: send `suite.log`, the output of
`macon selftest --quick` and of `macon suite status`, and say which step of
this guide you were on.

---

## Appendix: commands at a glance

```bash
source ~/macon-venv/bin/activate && cd ~/macon-ws
macon doctor                                  # prerequisites
macon stack up | down                         # management plane + cluster
macon selftest [--quick] [--clean]            # is the testbed working?
macon suite init   paper-suite.yaml           # the suite file (once)
macon suite plan   paper-suite.yaml           # steps, runs, hours
macon suite run    paper-suite.yaml --yes     # everything; resumes
macon suite status paper-suite.yaml           # progress
macon suite check  paper-suite.yaml           # the checks again
macon suite figures paper-suite.yaml          # PNG figures (pip install matplotlib)
```
