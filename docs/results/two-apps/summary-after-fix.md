# two-apps: 2 runs

Median per arm (range over seeds). QoS time columns in seconds.

| Arm | n | qos_mean | t_qos_ge_0_9 | t_qos_ge_0_5 | t_qos_lt_0_8 | qos_min | p95_max_s | migrations | pause_s | cost_units |
|---|---|---|---|---|---|---|---|---|---|---|
| none | 1 | 0.596 [0.596, 0.596] | 300 [300, 300] | 430 [430, 430] | 380 [380, 380] | 0.006 [0.006, 0.006] | 30 [30, 30] | 0 [0, 0] | 0 [0, 0] | 1040 [1040, 1040] |
| reactive | 1 | 0.788 [0.788, 0.788] | 455 [455, 455] | 555 [555, 555] | 220 [220, 220] | 0.077 [0.077, 0.077] | 18 [18, 18] | 11 [11, 11] | 211 [211, 211] | 1614 [1614, 1614] |

Paired by seed (b - a; exact Wilcoxon, two-sided).

| a | b | metric | n | median a | median b | median b - a | b better in | p |
|---|---|---|---|---|---|---|---|---|
| none | reactive | qos_mean | 1 | 0.596 | 0.788 | 0.192 | 1/1 | 1.0 |
| none | reactive | t_qos_ge_0_9 | 1 | 300 | 455 | 155 | 1/1 | 1.0 |
| none | reactive | t_qos_lt_0_8 | 1 | 380 | 220 | -160 | 1/1 | 1.0 |
| none | reactive | migrations | 1 | 0 | 11 | 11 | 0/1 | 1.0 |
| none | reactive | cost_units | 1 | 1040 | 1614 | 574 | 0/1 | 1.0 |
