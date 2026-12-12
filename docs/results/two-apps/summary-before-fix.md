# two-apps: 1 runs

Median per arm (range over seeds). QoS time columns in seconds.

| Arm | n | qos_mean | t_qos_ge_0_9 | t_qos_ge_0_5 | t_qos_lt_0_8 | qos_min | p95_max_s | migrations | pause_s | cost_units |
|---|---|---|---|---|---|---|---|---|---|---|
| reactive | 1 | 0.315 [0.315, 0.315] | 30 [30, 30] | 265 [265, 265] | 720 [720, 720] | 0.000 [0.000, 0.000] | 30 [30, 30] | 9 [9, 9] | 508 [508, 508] | 2396 [2396, 2396] |

Paired by seed (b - a; exact Wilcoxon, two-sided).

| a | b | metric | n | median a | median b | median b - a | b better in | p |
|---|---|---|---|---|---|---|---|---|
