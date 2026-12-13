# Packaging and releases (`pip install macon-testbed`)

The `macon` CLI is published as the distribution **macon-testbed** (the name
`macon` is taken on PyPI); the import package and the console script are both
`macon`. The agent library is a separate distribution, `macon-agent`
(`agent/pyproject.toml`).

## What the wheel contains

- the package `macon/` (without `macon/tests`), console script `macon = macon.cli:main`;
- `macon/_data/`: the repo files the CLI reads, copied at build time by
  `setup.py` from the list `SHIPPED` in `macon/paths.py` (k8s/base, k8s/apps,
  loadgen/, scripts/verify.sh, scripts/loadgen-schedule.py,
  scripts/agent-kubeconfig.sh, tools/netprobe, apps/, agent/ (build context
  and policies), ml/models) and the templates of `macon init` (compose.yaml,
  .env.example, management/, scenarios/). `EXCLUDE` in the same file drops
  caches, tests, local agent confs and the dash-check scenarios. The repo
  layout does not change; `MANIFEST.in` puts the same paths into the sdist.

`macon/paths.py` decides where files are:

| | git checkout (or editable install) | installed wheel |
|---|---|---|
| `paths.resource(...)` | the repo | `macon/_data/` |
| `paths.workspace()` | `$MACON_HOME`, else the repo root | `$MACON_HOME`, else the current directory |
| `paths.find(rel)` (paths written in a scenario) | workspace, then resources | workspace, then resources |

Adding a file the code reads: put it under a path listed in `SHIPPED` (or add
the path to `SHIPPED` and `MANIFEST.in`; `macon/tests/test_packaging.py`
checks both) and read it with `paths.resource(...)`, never with a path built
from `__file__`.

## Version

One source: `__version__` in `macon/__init__.py` (PEP 440: `0.10.0.dev0`,
`0.10.0rc1`, `0.10.0`). `pyproject.toml` reads it (`dynamic = ["version"]`),
`macon --version` prints it, and every run manifest records it
(`macon_version`). A version can be uploaded only once to an index: bump it
for every release.

## How a release works

1. Set `__version__` (for example `0.10.0`), update the README status table,
   commit, merge to `main`.
2. Tag it with the same version: `git tag v0.10.0 && git push origin v0.10.0`.
3. `.github/workflows/release.yml` runs on tags `v*`: it checks that the tag
   equals `v` + `__version__` (else it fails before building), builds the sdist
   and the wheel (`python -m build`), installs the wheel in a fresh venv and
   runs `macon init` / `validate` / `topology` in an empty directory, then
   publishes `dist/` to **TestPyPI** with trusted publishing (no token).
4. Check the release: `pip install --index-url https://test.pypi.org/simple/
   --extra-index-url https://pypi.org/simple/ macon-testbed==0.10.0`.

Real PyPI is the commented-out job `pypi` of the same workflow: enable it (and
its trusted publisher, environment `pypi`) once TestPyPI releases look right.

### One-time setup (maintainer)

On https://test.pypi.org (account with 2FA): *Your account -> Publishing ->
Add a new pending publisher* (GitHub):

| Field | Value |
|---|---|
| PyPI project name | `macon-testbed` |
| Owner | `marcolo-30` |
| Repository name | `macon-testbed` |
| Workflow name | `release.yml` |
| Environment name | `testpypi` |

On GitHub: *Settings -> Environments -> New environment* `testpypi`
(optionally restricted to tags `v*`).

## Build and check locally

```bash
python3 -m venv /tmp/b && /tmp/b/bin/pip install build
/tmp/b/bin/python -m build --outdir /tmp/dist        # sdist + wheel
python3 -m venv /tmp/v && /tmp/v/bin/pip install /tmp/dist/macon_testbed-*.whl
cd "$(mktemp -d)" && /tmp/v/bin/macon init ws && cd ws
/tmp/v/bin/macon validate scenarios/example.yaml && /tmp/v/bin/macon doctor
```

CI (`.github/workflows/ci.yml`) runs the same build + `init` + `validate` on
every push. Never upload by hand (`twine upload`): releases go through the tag.

## Limits

- Image builds with a local source (`docker build` of apps/, agent/,
  tools/netprobe) use the build contexts shipped in the wheel; a user's own
  `build:` context is looked up in the workspace first.
- The Makefile and the scripts other than the shipped ones (experiments, ML,
  backups) need the git checkout.
- `macon run` records the git SHA / dirty state of the workspace; outside a git
  repository both are empty.
