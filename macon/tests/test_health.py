"""Host stall detection from the probes' sample rate (no Prometheus needed)."""
import unittest

from macon import health


def series(values, step=5, t0=1000):
    return [(t0 + i * step, v) for i, v in enumerate(values)]


class Stalls(unittest.TestCase):
    def test_steady_run_has_none(self):
        self.assertEqual(health.find_stalls(series([20, 19, 21, 20, 18, 22] * 10)), [])

    def test_host_sleep(self):
        """ub-4arms reactive-s12: the probes fall to ~2/s, then no samples for 5 min."""
        pts = series([20] * 20 + [2.4] + [None] * 59 + [4.4, 14.5] + [20] * 20)
        self.assertEqual(health.find_stalls(pts), [(1100, 1405)])

    def test_short_dip_is_not_a_stall(self):
        self.assertEqual(health.find_stalls(series([20] * 10 + [None] * 5 + [20] * 10)), [])

    def test_stall_until_the_end(self):
        self.assertEqual(health.find_stalls(series([20] * 10 + [0.0] * 8)), [(1050, 1090)])

    def test_no_samples_at_all(self):
        self.assertEqual(health.find_stalls(series([None] * 4)), [(1000, 1015)])


if __name__ == "__main__":
    unittest.main()
