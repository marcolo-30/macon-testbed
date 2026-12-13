# Reference results (first approach)

These are the results of the first full run of the paper's experiments, on a
workstation (WSL 2, 16 logical CPUs, 9.7 GiB for Docker), with the testbed's
own example applications. They show **what a correct run looks like**: the
files you get, the numbers `macon report` prints and the checks of
`macon suite`. Use them when you run the suite with your own application
([paper-suite.md](paper-suite.md)).

Your numbers will not be the same, because your application, its load and your
server are different. What should hold is the **pattern**, and the
`macon suite` checks test it for you, step by step:

- the agents improve QoS over leaving the application where it starts (`none`);
- static cloud placement is the upper bound on QoS and the most expensive arm;
- under contention, agents that negotiate beat agents that cannot (isolated)
  and come close to one agent that sees every node (central).

All comparisons are paired by seed: each seed fixes the load, and every arm
runs it once. The p-values come from the exact two-sided Wilcoxon signed-rank
test, whose smallest possible value is 0.0039 with 9 pairs and 0.002 with 10.

The example application is `chain`, a synthetic three-service chain
(`gateway` -> `logic` -> `store`, µBench `chain-3` spec): `logic` burns 30 ms of
CPU per request and carries 64 MiB of state; it starts on `edge-1` next to the
gateway and is the component the agents move. It is the default app of the
suite template, so `macon suite` with the unchanged template reproduces these
experiments. The ablation adds `hello`, a two-component container app (the
bring-your-own-app example), as the second, competing application.

| Experiment | Suite step | Application | Load | Runs | Paired seeds |
|---|---|---|---|---|---|
| [Four arms](#four-arms) | `four-arms` | `chain` (`logic` migrable, starts on `edge-1`) | `ramp-burst` | 36 | 9 |
| [Ablation of cooperation](#ablation-of-cooperation) | `ablation` | `chain` on `edge-1` + `hello` on `edge-2`, both in domain d1 | `ramp-burst` | 40 | 10 |
| [Heterogeneous nodes](#heterogeneous-nodes-and-links) | `hetero` | `chain` on `edge-1` | `onoff-long` | 20 | 10 |

Each run took about 12.5 minutes (10 minutes of load plus reset, settle and
recovery). No run was lost to a crashed agent. The health check found no stall
in the ablation and heterogeneous experiments.

## Four arms

Scenario: `scenarios/ub-4arms.yaml` (the suite's `four-arms` step is the same
design with your app). Topology: two domains (d1 = `fog-1`, `edge-1`, `edge-2`;
d2 = `fog-2`, `edge-3`, `edge-4`), one cloud node; edge 1 core, fog 2, cloud 4.

| Metric (median [min, max]) | none | cloud | reactive | proactive |
|---|---|---|---|---|
| Mean QoS | 0.578 [0.555, 0.604] | 0.992 [0.991, 0.993] | 0.859 [0.829, 0.880] | 0.954 [0.886, 0.958] |
| Time QoS < 0.8 (s) | 360 [345, 375] | 0 | 150 [130, 180] | 40 [20, 140] |
| Time QoS >= 0.9 (s) | 345 [325, 365] | 715 [685, 730] | 495 [470, 530] | 575 [475, 585] |
| Migrations | 0 | 0 | 6 | 6 [6, 7] |
| Service pause (s) | 0 | 0 | 40 [38, 42] | 33 [30, 38] |
| Resource cost | 631 [614, 658] | 1790 [1745, 1864] | 1010 [968, 1078] | 1099 [1022, 1140] |

| Paired comparison (b - a) | Mean QoS | b better in | p |
|---|---|---|---|
| none -> reactive | +0.283 | 9/9 | 0.0039 |
| none -> proactive | +0.375 | 9/9 | 0.0039 |
| reactive -> proactive | +0.088 | 9/9 | 0.0039 |
| cloud -> proactive | -0.038 | 0/9 | 0.0039 |

Proactive costs about 8.5 % more than reactive (+86 units, in every seed) and
reaches 96 % of the cloud arm's QoS at 61 % of its cost. All agent migrations
stayed in domain d1 (`logic` to `fog-1` and back), so Contract Net was almost
never needed here; one call for proposals happened in the 18 agent runs.

![Mean QoS per run, four arms](img/reference/four-arms-qos.png)
![QoS vs cost, four arms](img/reference/four-arms-qos-cost.png)

## Ablation of cooperation

Scenario: `scenarios/cnp-ablation.yaml`. Two applications in domain d1 compete
for `fog-1`, which cannot host both overloaded components. (The suite's
`ablation` step uses two instances of your app instead, the second starting on
`edge-2`; the mechanism tested is the same.) The agent arms
differ only in what the agent of d1 may do:

| Arm | What the agent of d1 can do |
|---|---|
| `reactive` (cooperative) | its own domain, and nodes of d2 and the cloud obtained through Contract Net |
| `reactive-isolated` | its own domain only, no peers: if no node fits, the component stays |
| `reactive-central` | one agent for every node, no negotiation (idealised baseline) |

| Metric (median [min, max]) | none | isolated | cooperative | central |
|---|---|---|---|---|
| Mean QoS (both apps) | 0.639 [0.615, 0.694] | 0.738 [0.700, 0.761] | 0.806 [0.792, 0.816] | 0.799 [0.764, 0.808] |
| Time QoS < 0.8 (s) | 342 [310, 370] | 300 [275, 325] | 212 [205, 325] | 218 [205, 320] |
| Migrations | 0 | 6 [6, 7] | 11 | 11 [11, 12] |
| Service pause (s) | 0 | 95 [92, 126] | 209 [205, 238] | 211 [208, 243] |
| Resource cost | 1040 [1004, 1084] | 1345 [1297, 1407] | 1567 [1446, 1679] | 1599 [1474, 1762] |

| Paired comparison (b - a) | Mean QoS | b better in | p |
|---|---|---|---|
| none -> isolated | +0.107 | 10/10 | 0.002 |
| isolated -> cooperative | +0.070 | 10/10 | 0.002 |
| cooperative -> central | -0.003 | 3/10 | 0.16 (no difference) |

The cooperative agents opened 33 calls for proposals in 10 runs (32 awarded):
32 of their 110 migrations went to another domain (30 to `fog-2`, 2 to
`cloud-1`). The isolated agent could only use `fog-1` (31 of its 61 moves), so
the second component stayed on its saturated edge node.

![Mean QoS per run, ablation](img/reference/ablation-qos.png)
![QoS vs cost, ablation](img/reference/ablation-qos-cost.png)

The suite's `ablation` step also runs `proactive` and `proactive-isolated`.
They have no reference yet: this first run used the reactive policy only.

## Heterogeneous nodes and links

Scenario: `scenarios/hetero-n10.yaml`. `fog-1` has 3 cores, `edge-2` is a
2-core node, edge-to-parent-fog links are shorter (6 ms RTT) and edge-to-cloud
links slower (80 ms, 8 ms jitter, 10 Mbit/s).

| Metric (median [min, max]) | none | reactive |
|---|---|---|
| Mean QoS | 0.462 [0.405, 0.924] | 0.930 [0.921, 0.987] |
| Time QoS < 0.8 (s) | 430 [65, 505] | 50 [0, 55] |
| Migrations | 0 | 1 [0, 1] |
| Resource cost | 511 [461, 610] | 528 [439, 621] |

Reactive beats none in 10/10 seeds (+0.461, p = 0.002). The agent always moved
`logic` from `edge-1` to the 2-core `edge-2`, not to the larger but pricier
`fog-1`, so the cost barely changed (+14 units, p = 0.065). In two runs the
load did not saturate `edge-1` (seed 9 without agents, seed 4 with agents and
no migration). That is run-to-run variation of a shared host near the
saturation point. Expect a few such runs; the paired design absorbs them.

![Mean QoS per run, heterogeneous](img/reference/hetero-qos.png)

## The checks on these results

`macon suite check` on these reference results prints (abridged):

```text
--- checks: four-arms
PASS  all 4 arm(s) have at least 8 of 10 valid seeds
PASS  the load stresses the app: without agents QoS < 0.8 for 360 s, mean QoS 0.58
PASS  reactive: 54 migrations over the runs
PASS  proactive: 56 migrations over the runs
PASS  reactive vs none: mean QoS +0.283 (median of pairs), better in 9/9 seeds, p = 0.00391
PASS  proactive vs reactive: mean QoS +0.088 (median of pairs), better in 9/9 seeds, p = 0.00391
PASS  cloud vs reactive (upper bound): mean QoS +0.134 (median of pairs), better in 9/9 seeds, p = 0.00391
PASS  cost: cloud 1790 vs reactive 1010 units

--- checks: ablation
PASS  Contract Net used: 33 calls, 32 awards
PASS  cooperative vs isolated: mean QoS +0.070 (median of pairs), better in 10/10 seeds, p = 0.00195
PASS  central vs cooperative: mean QoS -0.003, p = 0.16

--- checks: hetero
PASS  the load stresses the app: without agents QoS < 0.8 for 430 s, mean QoS 0.46
PASS  reactive vs none: mean QoS +0.461 (median of pairs), better in 10/10 seeds, p = 0.00195

--- checks: train   (the breach predictor of chain)
PASS  180 of 505 healthy samples precede a breach (36%)
PASS  tree (leave-one-run-out): F1 0.91, breaches predicted early 97%
```

## What a results directory looks like

```text
results/
  paper-four-arms-none-s1/            one directory per run: <scenario>-<arm>-s<seed>
    manifest.json                     run id, git / package version, seed, arm, times, status, health
    scenario.yaml, load.yaml          exactly what ran
    apps/<app>/                       the agent's view of each app (app.conf, metrics.conf)
    load-k6-load.log                  k6 summary (requests, latency)
  paper-four-arms-reactive-s1/
    ...
    agent-d1/events.jsonl             every decision, migration and Contract Net message
    agent-d1/agent.log
  paper-four-arms-report/
    summary.md                        medians per arm and paired comparisons (the tables above)
    runs.csv, runs.json               one row per run (QoS, times, migrations, pause, cost, valid)
  ml/myapp-h30.csv                    the training dataset (step train)
models/tree-myapp-h30.pkl             the breach predictor (+ .json and -report.json)
```

Figures like the ones above: `macon suite figures paper-suite.yaml` (every
finished step, into `results/<suite>-figures/`), or for any report
`python3 -m macon.figures results/<scenario>-report --out figures/`. Both need
`pip install matplotlib`.
