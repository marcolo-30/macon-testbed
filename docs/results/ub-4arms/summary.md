# ub-4arms: 36 runs

Testbed stalled 295 s during ub-4arms-reactive-s12 (host sleep or freeze): seed 12 dropped from every arm.

Median per arm (range over seeds). QoS time columns in seconds.

| Arm | n | qos_mean | t_qos_ge_0_9 | t_qos_ge_0_5 | t_qos_lt_0_8 | qos_min | p95_max_s | migrations | pause_s | cost_units |
|---|---|---|---|---|---|---|---|---|---|---|
| none | 9 | 0.578 [0.555, 0.604] | 345 [325, 365] | 400 [380, 425] | 360 [345, 375] | 0.013 [0.011, 0.016] | 20 [20, 20] | 0 [0, 0] | 0 [0, 0] | 631 [614, 658] |
| cloud | 9 | 0.992 [0.991, 0.993] | 715 [685, 730] | 715 [685, 730] | 0.000 [0.000, 0.000] | 0.981 [0.968, 0.983] | 0.300 [0.299, 1.125] | 0 [0, 0] | 0 [0, 0] | 1790 [1745, 1864] |
| reactive | 9 | 0.859 [0.829, 0.880] | 495 [470, 530] | 630 [600, 645] | 150 [130, 180] | 0.106 [0.000, 0.157] | 8.515 [4.919, 30] | 6 [6, 6] | 40 [38, 42] | 1010 [968, 1078] |
| proactive | 9 | 0.954 [0.886, 0.958] | 575 [475, 585] | 715 [640, 730] | 40 [20, 140] | 0.728 [0.000, 0.771] | 4.352 [2.936, 30] | 6 [6, 7] | 33 [30, 38] | 1099 [1022, 1140] |

Paired by seed (b - a; exact Wilcoxon, two-sided).

| a | b | metric | n | median a | median b | median b - a | b better in | p |
|---|---|---|---|---|---|---|---|---|
| none | cloud | qos_mean | 9 | 0.578 | 0.992 | 0.414 | 9/9 | 0.0039 |
| none | cloud | t_qos_ge_0_9 | 9 | 345 | 715 | 365 | 9/9 | 0.0039 |
| none | cloud | t_qos_lt_0_8 | 9 | 360 | 0.000 | -360 | 9/9 | 0.0039 |
| none | cloud | migrations | 9 | 0 | 0 | 0 | 0/9 | 1.0 |
| none | cloud | cost_units | 9 | 631 | 1790 | 1162 | 0/9 | 0.0039 |
| none | reactive | qos_mean | 9 | 0.578 | 0.859 | 0.283 | 9/9 | 0.0039 |
| none | reactive | t_qos_ge_0_9 | 9 | 345 | 495 | 155 | 9/9 | 0.0039 |
| none | reactive | t_qos_lt_0_8 | 9 | 360 | 150 | -205 | 9/9 | 0.0039 |
| none | reactive | migrations | 9 | 0 | 6 | 6 | 0/9 | 0.0039 |
| none | reactive | cost_units | 9 | 631 | 1010 | 390 | 0/9 | 0.0039 |
| none | proactive | qos_mean | 9 | 0.578 | 0.954 | 0.375 | 9/9 | 0.0039 |
| none | proactive | t_qos_ge_0_9 | 9 | 345 | 575 | 230 | 9/9 | 0.0039 |
| none | proactive | t_qos_lt_0_8 | 9 | 360 | 40 | -310 | 9/9 | 0.0039 |
| none | proactive | migrations | 9 | 0 | 6 | 6 | 0/9 | 0.0039 |
| none | proactive | cost_units | 9 | 631 | 1099 | 474 | 0/9 | 0.0039 |
| cloud | reactive | qos_mean | 9 | 0.992 | 0.859 | -0.134 | 0/9 | 0.0039 |
| cloud | reactive | t_qos_ge_0_9 | 9 | 715 | 495 | -220 | 0/9 | 0.0039 |
| cloud | reactive | t_qos_lt_0_8 | 9 | 0.000 | 150 | 150 | 0/9 | 0.0039 |
| cloud | reactive | migrations | 9 | 0 | 6 | 6 | 0/9 | 0.0039 |
| cloud | reactive | cost_units | 9 | 1790 | 1010 | -772 | 9/9 | 0.0039 |
| cloud | proactive | qos_mean | 9 | 0.992 | 0.954 | -0.038 | 0/9 | 0.0039 |
| cloud | proactive | t_qos_ge_0_9 | 9 | 715 | 575 | -145 | 0/9 | 0.0039 |
| cloud | proactive | t_qos_lt_0_8 | 9 | 0.000 | 40 | 40 | 0/9 | 0.0039 |
| cloud | proactive | migrations | 9 | 0 | 6 | 6 | 0/9 | 0.0039 |
| cloud | proactive | cost_units | 9 | 1790 | 1099 | -692 | 9/9 | 0.0039 |
| reactive | proactive | qos_mean | 9 | 0.859 | 0.954 | 0.088 | 9/9 | 0.0039 |
| reactive | proactive | t_qos_ge_0_9 | 9 | 495 | 575 | 75 | 9/9 | 0.0039 |
| reactive | proactive | t_qos_lt_0_8 | 9 | 150 | 40 | -115 | 9/9 | 0.0039 |
| reactive | proactive | migrations | 9 | 6 | 6 | 0 | 0/9 | 0.5 |
| reactive | proactive | cost_units | 9 | 1010 | 1099 | 86 | 0/9 | 0.0039 |
