"""macon/proc.py: quiet external commands, `macon -v` streams them.

    python3 -m unittest macon.tests.test_proc
"""
import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from unittest import mock

from macon import cli, proc

PY = sys.executable


class ProcTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("MACON_VERBOSE", None)

    def test_quiet_success_captures_stdout_and_stderr(self):
        p = proc.run([PY, "-c", "import sys; print('out'); print('DEPRECATED', file=sys.stderr)"])
        self.assertEqual(p.returncode, 0)
        self.assertIn("out", p.stdout)
        self.assertIn("DEPRECATED", p.stdout)        # stderr is captured too, not shown

    def test_quiet_failure_shows_the_tail_and_raises(self):
        err = io.StringIO()
        code = "import sys; [print(i) for i in range(50)]; sys.exit(3)"
        with redirect_stderr(err), self.assertRaises(subprocess.CalledProcessError) as cm:
            proc.run([PY, "-c", code])
        self.assertEqual(cm.exception.returncode, 3)
        shown = err.getvalue()
        self.assertIn("exit 3, last 20 of 50 lines", shown)
        self.assertIn("    | 49", shown)
        self.assertNotIn("    | 29\n", shown)

    def test_no_check_returns_the_failure(self):
        self.assertEqual(proc.run([PY, "-c", "raise SystemExit(2)"], check=False).returncode, 2)

    def test_verbose_streams(self):
        os.environ["MACON_VERBOSE"] = "1"
        with mock.patch.object(proc.subprocess, "run") as run:
            proc.run(["docker", "build", "."])
        self.assertNotIn("stdout", run.call_args.kwargs)
        self.assertTrue(run.call_args.kwargs["check"])

    def test_verbose_values(self):
        for v, want in (("", False), ("0", False), ("1", True), ("yes", True)):
            os.environ["MACON_VERBOSE"] = v
            self.assertEqual(proc.verbose(), want, v)

    def test_cli_flag_sets_the_environment_for_child_processes(self):
        with mock.patch("macon.doctor.main", return_value=0):
            self.assertEqual(cli.main(["-v", "doctor"]), 0)
        self.assertEqual(os.environ.get("MACON_VERBOSE"), "1")


if __name__ == "__main__":
    unittest.main()
