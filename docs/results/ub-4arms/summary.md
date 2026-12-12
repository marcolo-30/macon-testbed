# ub-4arms: 40 runs

Median per arm (range over seeds). QoS time columns in seconds.

| Arm | n | qos_mean | t_qos_ge_0_9 | t_qos_ge_0_5 | t_qos_lt_0_8 | qos_min | p95_max_s | migrations | pause_s | cost_units |
|---|---|---|---|---|---|---|---|---|---|---|
| none | 10 | 0.579 [0.555, 0.613] | 348 [325, 365] | 400 [380, 430] | 358 [330, 375] | 0.014 [0.011, 0.016] | 20 [19, 20] | 0.000 [0, 0] | 0.000 [0, 0] | 631 [602, 658] |
| cloud | 10 | 0.992 [0.991, 0.994] | 718 [685, 730] | 718 [685, 730] | 0.000 [0.000, 0.000] | 0.982 [0.968, 0.986] | 0.300 [0.299, 1.125] | 0.000 [0, 0] | 0.000 [0, 0] | 1788 [1704, 1864] |
| reactive | 10 | 0.858 [0.632, 0.880] | 495 [470, 530] | 630 [600, 645] | 152 [130, 445] | 0.102 [0.000, 0.157] | 8.602 [4.919, 30] | 6.000 [6, 6] | 40 [38, 42] | 1016 [968, 1340] |
| proactive | 10 | 0.954 [0.886, 0.964] | 575 [475, 615] | 718 [640, 730] | 40 [5.000, 140] | 0.745 [0.000, 0.795] | 14 [2.936, 30] | 6.000 [6, 7] | 33 [27, 38] | 1097 [1022, 1140] |

Paired by seed (b - a; exact Wilcoxon, two-sided).

| a | b | metric | n | median a | median b | median b - a | b better in | p |
|---|---|---|---|---|---|---|---|---|
| none | cloud | qos_mean | 10 | 0.579 | 0.992 | 0.413 | 10/10 | 0.002 |
| none | cloud | t_qos_ge_0_9 | 10 | 348 | 718 | 365 | 10/10 | 0.002 |
| none | cloud | t_qos_lt_0_8 | 10 | 358 | 0.000 | -358 | 10/10 | 0.002 |
| none | cloud | migrations | 10 | 0.000 | 0.000 | 0.000 | 0/10 | 1.0 |
| none | cloud | cost_units | 10 | 631 | 1788 | 1160 | 0/10 | 0.002 |
| none | reactive | qos_mean | 10 | 0.579 | 0.858 | 0.279 | 10/10 | 0.002 |
| none | reactive | t_qos_ge_0_9 | 10 | 348 | 495 | 152 | 10/10 | 0.002 |
| none | reactive | t_qos_lt_0_8 | 10 | 358 | 152 | -205 | 9/10 | 0.0039 |
| none | reactive | migrations | 10 | 0.000 | 6.000 | 6.000 | 0/10 | 0.002 |
| none | reactive | cost_units | 10 | 631 | 1016 | 391 | 0/10 | 0.002 |
| none | proactive | qos_mean | 10 | 0.579 | 0.954 | 0.368 | 10/10 | 0.002 |
| none | proactive | t_qos_ge_0_9 | 10 | 348 | 575 | 230 | 10/10 | 0.002 |
| none | proactive | t_qos_lt_0_8 | 10 | 358 | 40 | -312 | 10/10 | 0.002 |
| none | proactive | migrations | 10 | 0.000 | 6.000 | 6.000 | 0/10 | 0.002 |
| none | proactive | cost_units | 10 | 631 | 1097 | 471 | 0/10 | 0.002 |
| cloud | reactive | qos_mean | 10 | 0.992 | 0.858 | -0.134 | 0/10 | 0.002 |
| cloud | reactive | t_qos_ge_0_9 | 10 | 718 | 495 | -220 | 0/10 | 0.002 |
| cloud | reactive | t_qos_lt_0_8 | 10 | 0.000 | 152 | 152 | 0/10 | 0.002 |
| cloud | reactive | migrations | 10 | 0.000 | 6.000 | 6.000 | 0/10 | 0.002 |
| cloud | reactive | cost_units | 10 | 1788 | 1016 | -765 | 10/10 | 0.002 |
| cloud | proactive | qos_mean | 10 | 0.992 | 0.954 | -0.038 | 0/10 | 0.002 |
| cloud | proactive | t_qos_ge_0_9 | 10 | 718 | 575 | -142 | 0/10 | 0.002 |
| cloud | proactive | t_qos_lt_0_8 | 10 | 0.000 | 40 | 40 | 0/10 | 0.002 |
| cloud | proactive | migrations | 10 | 0.000 | 6.000 | 6.000 | 0/10 | 0.002 |
| cloud | proactive | cost_units | 10 | 1788 | 1097 | -691 | 10/10 | 0.002 |
| reactive | proactive | qos_mean | 10 | 0.858 | 0.954 | 0.091 | 10/10 | 0.002 |
| reactive | proactive | t_qos_ge_0_9 | 10 | 495 | 575 | 78 | 10/10 | 0.002 |
| reactive | proactive | t_qos_lt_0_8 | 10 | 152 | 40 | -115 | 10/10 | 0.002 |
| reactive | proactive | migrations | 10 | 6.000 | 6.000 | 0.000 | 0/10 | 0.5 |
| reactive | proactive | cost_units | 10 | 1016 | 1097 | 76 | 1/10 | 0.084 |
