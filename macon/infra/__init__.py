"""Infrastructure backends: where the plane under test runs.

    backend("k3d")       the emulated continuum on k3d (macon/infra/k3d.py)
    backend("existing")  a cluster you already have (macon/infra/existing.py)

Every backend module exposes:

    plan(scenario, log=print) -> list[str]     human-readable changes, no side effects
    up(scenario, yes=False, log=print) -> str  creates / updates; returns the kubeconfig path
    down(scenario, log=print)
    status(scenario, log=print) -> dict

macon/infra/incluster.py renders and applies the measurement layer (OTel agents,
network probe) on any backend. This module imports nothing eagerly, so
macon.infra.defaults can be used without pulling in a backend.
"""
import importlib

BACKENDS = ("k3d", "existing")


def backend(name):
    """The backend module called `name` (imported on first use)."""
    if name not in BACKENDS:
        raise ValueError(f"unknown infra backend '{name}' (backends: {', '.join(BACKENDS)})")
    return importlib.import_module(f"macon.infra.{name}")


def of(scenario):
    """The backend module of a resolved scenario (infra.backend, default k3d)."""
    return backend((scenario.get("infra") or {}).get("backend", "k3d"))
