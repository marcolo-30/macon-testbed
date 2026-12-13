"""macon/progress.py: bars and activity lines (fake clocks and streams).

    python3 -m unittest macon.tests.test_progress
"""
import io
import os
import unittest
from unittest import mock

from macon import progress


class TTY(io.StringIO):
    def isatty(self):
        return True


class ProgressTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("MACON_NO_PROGRESS", None)
        os.environ.pop("MACON_VERBOSE", None)

    def test_fmt(self):
        self.assertEqual([progress.fmt(s) for s in (5, 75, 3725)], ["5s", "1m15s", "1h02m"])

    def test_bar_line(self):
        line = progress.bar_line("load", 259, 631)
        self.assertIn(" 41%", line)
        self.assertIn("4m19s / 10m31s", line)
        self.assertIn("finishing, +30s", progress.bar_line("load", 661, 631))
        self.assertIn("100%", progress.bar_line("load", 661, 631))

    def test_bar_on_a_terminal_redraws_in_place(self):
        out = TTY()
        b = progress.Bar("load", 100, stream=out)
        for t in (10, 50, 100):
            b.update(t)
        b.close()
        text = out.getvalue()
        self.assertEqual(text.count("\r\033[K"), 3)
        self.assertTrue(text.endswith("\n"))
        self.assertIn("100%", text)

    def test_bar_in_a_log_prints_quarters_only(self):
        out = io.StringIO()
        b = progress.Bar("load", 100, stream=out)
        for t in range(0, 101, 5):
            b.update(t)
        b.close()
        lines = out.getvalue().splitlines()
        self.assertEqual([l.split("]")[1].split("%")[0].strip() for l in lines], ["25", "50", "75", "100"])
        self.assertNotIn("\r", out.getvalue())

    def test_no_progress_env(self):
        os.environ["MACON_NO_PROGRESS"] = "1"
        out = TTY()
        b = progress.Bar("load", 100, stream=out)
        b.update(50)
        b.close()
        self.assertEqual(out.getvalue(), "")

    def test_wait_sleeps_the_whole_time(self):
        slept = []
        out = io.StringIO()
        clock = [0.0]

        def sleep(s):
            slept.append(s)
            clock[0] += s
        with mock.patch.object(progress.time, "monotonic", side_effect=lambda: clock[0]):
            progress.wait("settling", 3, sleep=sleep, stream=out)
        self.assertAlmostEqual(sum(slept), 3)
        self.assertIn("100%", out.getvalue())

    def test_activity_is_silent_off_a_terminal_and_when_verbose(self):
        out = io.StringIO()
        with progress.activity("k3d cluster create", "1-3 min", stream=out):
            pass
        self.assertEqual(out.getvalue(), "")
        os.environ["MACON_VERBOSE"] = "1"
        tty = TTY()
        with progress.activity("k3d cluster create", "1-3 min", stream=tty):
            pass
        self.assertEqual(tty.getvalue(), "")

    def test_short_activity_prints_nothing(self):
        tty = TTY()
        with progress.activity("docker build", stream=tty):
            pass                                     # under 2 s: no spinner, no "done" line
        self.assertEqual(tty.getvalue(), "")

    def test_lines_fit_the_terminal(self):
        with mock.patch.object(progress.shutil, "get_terminal_size", return_value=os.terminal_size((40, 24))):
            out = TTY()
            b = progress.Bar("load", 631, stream=out)
            b.update(700)
            b.close()
        drawn = out.getvalue().split("\r\033[K")[-1].rstrip("\n")
        self.assertLess(len(drawn), 40)

    def test_describe(self):
        self.assertEqual(progress.describe(["k3d", "cluster", "create", "--config", "x.yaml"]),
                         ("k3d cluster create", "1-3 min"))
        self.assertEqual(progress.describe(["docker", "build", "-q", "-t", "a:dev", "ctx"])[0], "docker build")
        self.assertEqual(progress.describe(["sudo", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install",
                                            "-y", "docker.io"]), ("apt-get install", "1-3 min"))
        self.assertEqual(progress.describe(["kubectl", "apply", "-f", "-"]), ("kubectl apply", ""))


if __name__ == "__main__":
    unittest.main()
