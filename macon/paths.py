"""Where macon finds its files: resources it ships vs. the user's workspace.

Two kinds of files:

- resources: what the code reads and never changes (k8s/base and k8s/apps
  manifests, loadgen/, scripts/verify.sh, tools/netprobe, apps/ build contexts and
  the SDK, the agent/ build context and policies, ml/models, and the templates
  that `macon init` copies). In a wheel they live in the package (macon/_data/,
  copied there at build time from the repo paths in SHIPPED, see setup.py); in a
  git checkout they are read from the repo itself.
- the workspace: what the user owns and macon writes (compose.yaml, .env,
  management/ configs, scenarios/, results/, the generated kubeconfigs under
  infra/.generated and workloads/.generated). It is $MACON_HOME if set; else,
  when running from a git checkout, the repo root (the workflow of v0.9 and
  earlier is unchanged); else the current directory (`macon init` creates one).

A path the user writes in a scenario (an app spec, a build context, a policy
model) is looked up with find(): the workspace first, then the resources, so
`apps/examples/hello.yaml` works in a fresh workspace and a user file of the
same name takes precedence.

This module imports only the standard library: setup.py reads SHIPPED from it.
"""
import os
from importlib import resources as _resources
from pathlib import Path

# The checkout root when running from the repo (the parent of the package).
REPO = Path(__file__).resolve().parent.parent
_DATA = "_data"

# Repo paths copied into the wheel (macon/_data/<same path>). Directories are
# copied whole, minus EXCLUDE. Keep in sync with MANIFEST.in (sdist).
SHIPPED = (
    "k8s/base",
    "k8s/apps",
    "loadgen",
    "scripts/verify.sh",
    "scripts/loadgen-schedule.py",
    "scripts/agent-kubeconfig.sh",
    "tools/netprobe",
    "apps",
    "agent",
    "ml/models",
    "ml/build_dataset.py",          # `macon suite` trains the breach predictor of the user's app
    "ml/train_tree.py",
    "ml/requirements.txt",
    # templates of `macon init` (the workspace)
    "compose.yaml",
    ".env.example",
    "management",
    "scenarios",
)
# Never shipped: caches, local agent confs written per run, the agent's tests,
# and the development-only dashboard scenarios.
EXCLUDE = ("__pycache__", "*.pyc", "tests", "policy.conf", "policy-a.conf", "policy-b.conf",
           "policy-cloud.conf", "dash-check*.yaml",
           # the oncology pipeline (v0.5-v0.6, docker compose) stays in the repo, not in the package
           "onco-pipeline", "onco-pipeline.yaml", "hosp-*.yaml", "macon-agent-rbac-hosp-*.yaml", "*onco*.conf",
           "continuum-onco.json", ".venv", "venv", "*.egg-info")


def data_dir():
    """macon/_data of an installed wheel, or None (running from a checkout)."""
    try:
        d = _resources.files("macon").joinpath(_DATA)
    except (ModuleNotFoundError, TypeError):
        return None
    if isinstance(d, Path) and d.is_dir():
        return d
    return None


def checkout():
    """The repo root when macon runs from a git checkout (also an editable install), else None."""
    if (REPO / "Makefile").is_file() and (REPO / "k8s" / "base").is_dir() and (REPO / "macon").is_dir():
        return REPO
    return None


def resource_root():
    """Directory that holds the resources (same layout as the repo)."""
    d = data_dir()
    if d is not None:
        return d
    if checkout() is not None:
        return REPO
    raise FileNotFoundError("macon resources not found: neither macon/_data (a wheel) nor a git checkout; "
                            "reinstall macon-testbed")


def resource(*parts):
    """Path of a shipped resource, e.g. resource("k8s", "base", "netprobe.yaml")."""
    return resource_root().joinpath(*parts)


def workspace():
    """$MACON_HOME, else the checkout root, else the current directory."""
    home = os.environ.get("MACON_HOME")
    if home:
        return Path(home).expanduser().resolve()
    root = checkout()
    if root is not None and data_dir() is None:
        return root
    return Path.cwd()


def find(rel):
    """A user-given relative path: in the workspace if it exists there, else the shipped
    resource of that name (absolute paths are returned as they are). When neither exists,
    the workspace path (so error messages name the file the user is expected to create)."""
    p = Path(rel).expanduser()
    if p.is_absolute():
        return p
    ws = workspace() / p
    if ws.exists():
        return ws
    try:
        res = resource_root() / p
    except FileNotFoundError:
        return ws
    return res if res.exists() else ws


def display(path):
    """`path` relative to the workspace when it is inside it (for messages)."""
    path = Path(path)
    try:
        return str(path.relative_to(workspace()))
    except ValueError:
        return str(path)

