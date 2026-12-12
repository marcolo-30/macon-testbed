import contextlib
import io
import os
import tempfile
import unittest

from macon import cli


class ValidateReadsTheSpec(unittest.TestCase):
    def run_validate(self, text):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.yaml")
            with open(path, "w") as f:
                f.write(text)
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                return cli.main(["validate", path]), err.getvalue()

    def test_bundled_scenario_is_valid(self):
        with open("scenarios/byoa-hello.yaml") as f:
            self.assertEqual(self.run_validate(f.read())[0], 0)

    def test_missing_spec_file_fails(self):
        with open("scenarios/byoa-hello.yaml") as f:
            text = f.read().replace("apps/examples/hello.yaml", "apps/examples/nope.yaml")
        rc, err = self.run_validate(text)
        self.assertEqual(rc, 1)
        self.assertIn("nope.yaml", err)


if __name__ == "__main__":
    unittest.main()
