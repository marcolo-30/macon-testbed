# two-apps: two applications, one agent (v0.8)

(The µBench app is now called `chain`; in this run it was still called `ub1`.)

Scenario [`scenarios/two-apps.yaml`](../../../scenarios/two-apps.yaml), seed 1: `ub1`
(µBench chain-3) starts on edge-1 and `hello` (a `container` app, `apps/examples/hello`)
on edge-2, both in domain d1, so one agent (`agent-d1`) manages both
(`agents.per_app`: ub1 priority 1, hello 2). Both saturate their edge in each burst of
the `ramp-burst` load and want the same fog-1.

| Run | ub1 QoS · time < 0.8 | hello QoS · time < 0.8 | Migrations |
|---|---|---|---|
| No agent | 0.495 · 405 s | 0.646 · 305 s | 0 |
| Reactive, before the fix (commit 5098b1a..f3840ac) | 0.162 · 640 s | 0.387 · 565 s | 9 |
| **Reactive, with the fix (9f7131e)** | **0.845 · 155 s** | **0.757 · 225 s** | 11 |

Before the fix, `logic` ping-ponged across six nodes (508 s paused): the 60 s dwell
counted from when the new pod appeared while a rollout took up to 75 s, so a component
left again before its QoS window had renewed, and nothing stopped a move back to a node it
had just left. The fix counts the dwell from Ready on the target and forbids returning
within `revisit_s` (300 s) to a node just left, except home. With it, each component
leaves in every burst, to a different node, and returns home in the quiet periods.

![QoS over time](two_apps_qos.png)
![Placement over time](two_apps_placement.png)

One seed: it validates the mechanism, not a statistical result. Per-run QoS here is per
app; `summary-*.md` (from `macon report`) average the QoS of both apps.

Files: `two_apps_timeseries.json` (QoS and placement from Prometheus),
`make_two_apps.py` (figures; `--refresh` re-reads Prometheus, needs the runs in
`results/`), PDFs for LaTeX.
