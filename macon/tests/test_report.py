"""Experiment report: paired comparison of arms (no Prometheus needed)."""
import unittest

from macon import report


class Compare(unittest.TestCase):
    def test_wilcoxon_all_better(self):
        w, p_less, p_two = report.wilcoxon_exact([-1, -2, -3, -4, -5])
        self.assertEqual(w, 0)
        self.assertAlmostEqual(p_less, 1 / 32)
        self.assertAlmostEqual(p_two, 2 / 32)

    def test_pairs_by_seed(self):
        rows = []
        for seed in (11, 12, 13):
            rows.append({"arm": "reactive", "seed": seed, **{k: 1.0 for k in report.METRICS}, "qos_mean": 0.7})
            rows.append({"arm": "proactive", "seed": seed, **{k: 1.0 for k in report.METRICS}, "qos_mean": 0.8 + seed / 1000})
        rows.append({"arm": "proactive", "seed": 14, **{k: 1.0 for k in report.METRICS}})   # unpaired: ignored
        c = {x["metric"]: x for x in report.compare(rows, ["reactive", "proactive"])}
        self.assertEqual(c["qos_mean"]["n"], 3)
        self.assertEqual(c["qos_mean"]["b_better_in"], 3)
        self.assertAlmostEqual(c["qos_mean"]["median_diff_b_minus_a"], 0.112)


if __name__ == "__main__":
    unittest.main()
