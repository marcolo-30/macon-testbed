"""Build hook only (metadata: pyproject.toml): copies the repo resources listed in
macon/paths.py SHIPPED into the wheel as macon/_data/<same path>, so the repo
layout stays as it is. Editable installs read them from the checkout instead."""
import runpy
import shutil
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

HERE = Path(__file__).resolve().parent
_paths = runpy.run_path(str(HERE / "macon" / "paths.py"))


class BuildWithResources(build_py):
    def run(self):
        super().run()
        if getattr(self, "editable_mode", False):
            return
        dest = Path(self.build_lib) / "macon" / "_data"
        shutil.rmtree(dest, ignore_errors=True)     # a reused build/ must not keep removed resources
        ignore = shutil.ignore_patterns(*_paths["EXCLUDE"])
        for rel in _paths["SHIPPED"]:
            src, out = HERE / rel, dest / rel
            if not src.exists():
                raise SystemExit(f"setup.py: resource {rel} missing (macon/paths.py SHIPPED)")
            out.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, out, ignore=ignore, dirs_exist_ok=True)
            else:
                shutil.copy2(src, out)


setup(cmdclass={"build_py": BuildWithResources})
