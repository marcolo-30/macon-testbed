"""Lazy loading of the application and agent plug-ins.

- macon/apps/<type>.py (type with '-' -> '_'): render(app, scenario) -> list[str],
  agent_conf(app, scenario) -> dict, metrics_conf(app, scenario) -> dict,
  optional build(), load_job(app, scenario, seed, run_id) -> list[str],
  reset(app, scenario, run_id) and collect(app, scenario, run_id, outdir).
- macon/agents.py: render(scenario, arm, run_id) -> list[str], optional build()
  and collect(scenario, run_id, outdir).

A missing module is reported once and skipped, so the pipeline runs with
whatever parts exist.
"""
import importlib

_warned = set()


def _import(modname, log):
    try:
        return importlib.import_module(modname)
    except ModuleNotFoundError as e:
        if e.name != modname and not modname.startswith(f"{e.name}."):
            raise                       # the plug-in exists but one of its imports is missing
        if modname not in _warned:
            _warned.add(modname)
            log(f"    [skip] {modname} not found (plug-in not written yet)")
        return None


def app_module(app_type, log=print):
    return _import(f"macon.apps.{app_type.replace('-', '_')}", log)


def agents_module(log=print):
    return _import("macon.agents", log)


def app_confs(scenario, log=print):
    """{app name: {"app_conf": dict, "metrics_conf": dict}} for the apps whose plug-in exists.

    The agents plug-in can use it to build each domain agent's configuration.
    """
    out = {}
    for app in scenario["apps"]:
        mod = app_module(app["type"], log)
        if mod is not None:
            out[app["name"]] = {"app_conf": mod.agent_conf(app, scenario),
                                "metrics_conf": mod.metrics_conf(app, scenario)}
    return out
