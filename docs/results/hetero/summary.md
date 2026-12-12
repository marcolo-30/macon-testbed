# hetero: 2 runs

Median per arm (range over seeds). QoS time columns in seconds.

| Arm | n | qos_mean | t_qos_ge_0_9 | t_qos_ge_0_5 | t_qos_lt_0_8 | qos_min | p95_max_s | migrations | pause_s | cost_units |
|---|---|---|---|---|---|---|---|---|---|---|
| none | 1 | 0.389 [0.389, 0.389] | 210 [210, 210] | 245 [245, 245] | 490 [490, 490] | 0.000 [0.000, 0.000] | 9.758 [9.758, 9.758] | 0 [0, 0] | 0 [0, 0] | 549 [549, 549] |
| reactive | 1 | 0.934 [0.934, 0.934] | 650 [650, 650] | 665 [665, 665] | 50 [50, 50] | 0.143 [0.143, 0.143] | 3.732 [3.732, 3.732] | 1 [1, 1] | 7.000 [7.000, 7.000] | 557 [557, 557] |

Paired by seed (b - a; exact Wilcoxon, two-sided).

| a | b | metric | n | median a | median b | median b - a | b better in | p |
|---|---|---|---|---|---|---|---|---|
| none | reactive | qos_mean | 1 | 0.389 | 0.934 | 0.545 | 1/1 | 1.0 |
| none | reactive | t_qos_ge_0_9 | 1 | 210 | 650 | 440 | 1/1 | 1.0 |
| none | reactive | t_qos_lt_0_8 | 1 | 490 | 50 | -440 | 1/1 | 1.0 |
| none | reactive | migrations | 1 | 0 | 1 | 1 | 0/1 | 1.0 |
| none | reactive | cost_units | 1 | 549 | 557 | 8.300 | 0/1 | 1.0 |
