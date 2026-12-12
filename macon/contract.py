"""Live check of the application QoS contract (docs/scenario.md section 2).

`macon validate --live` asks Prometheus, for every app of the scenario, whether
the series the agents read exist with the right labels and values:

  app_qos{app}                          required: one series, 0..1, labels domain and continuum_node
  app_arrivals_total{app}               required by reactive / proactive
  app_stage_duration_seconds{app,component}   every component (proactive reads it)
  app_offered_cores{app,component}      every migrable component

The app must be deployed and have received some load in the last `window_s`.
"""
import json
import urllib.parse
import urllib.request

from macon import plugins

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
NEEDS_ARRIVALS = ("reactive", "proactive")
NO_LOAD = " (counters appear with the first request: check during or right after a load)"


def query(url, expr):
    u = f"{url}/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    body = json.load(urllib.request.urlopen(u, timeout=30))
    if body.get("status") != "success":
        raise RuntimeError(f"Prometheus: {body.get('error', body)}")
    return body["data"]["result"]


def components(app, scenario, log=print):
    """{component: migrable} from the app plug-in's agent conf."""
    mod = plugins.app_module(app["type"], log)
    if mod is None:
        return {}
    conf = mod.agent_conf(app, scenario)
    conf = json.loads(conf) if isinstance(conf, str) else conf
    return {name: bool(spec.get("migrable")) for name, spec in (conf.get("components") or {}).items()}


def policies(scenario):
    arms = [a for a in scenario["arms"] if a not in ("none", "cloud")]
    return {scenario["agents"]["policy"] if a == "reactive" else a for a in arms}


def check_app(app, scenario, q, window_s=120, log=print):
    """[(status, what)] for one app; q(expr) -> Prometheus result list."""
    name, out = app["name"], []
    sel = f'app="{name}"'
    qos = q(f"max_over_time(app_qos{{{sel}}}[{window_s}s])")
    if not qos:
        out.append((FAIL, f"app_qos{{{sel}}}: no series in the last {window_s} s (deployed? exporting to the node's OTel agent?)"))
    else:
        sources = {(x["metric"].get("component"), x["metric"].get("continuum_node")) for x in qos}
        if len(sources) > 1:      # several processes of the entry are fine: the agent averages them
            out.append((WARN, "app_qos: from several components or nodes "
                        f"({', '.join(sorted(f'{c}@{n}' for c, n in sources))}); expected the entry only"))
        labels = qos[0]["metric"]
        missing = [k for k in ("domain", "continuum_node") if not labels.get(k)]
        if missing:
            out.append((FAIL, f"app_qos: missing labels {', '.join(missing)} (resource attributes / node OTel agent)"))
        elif labels["domain"] != app["domain"]:
            out.append((FAIL, f"app_qos: domain={labels['domain']}, the scenario says {app['domain']}"))
        bad = [s["value"][1] for s in qos if not 0.0 <= float(s["value"][1]) <= 1.0]
        if bad:
            out.append((FAIL, f"app_qos: values outside 0..1 ({', '.join(bad)})"))
        if not missing and not bad:
            out.append((PASS, f"app_qos: {float(qos[0]['value'][1]):.3f} on {labels['continuum_node']}"))
    arr = q(f"increase(app_arrivals_total{{{sel}}}[{window_s}s])")
    need = policies(scenario) & set(NEEDS_ARRIVALS)
    if not arr:
        out.append((FAIL if need else WARN, f"app_arrivals_total{{{sel}}}: no series in the last {window_s} s"
                    + (f" (needed by {', '.join(sorted(need))})" if need else "") + NO_LOAD))
    elif sum(float(s["value"][1]) for s in arr) <= 0:
        out.append((WARN, f"app_arrivals_total: no arrivals in the last {window_s} s (send some load first)"))
    else:
        out.append((PASS, f"app_arrivals_total: {sum(float(s['value'][1]) for s in arr):.0f} in {window_s} s"))
    comps = components(app, scenario, log)
    stage = {s["metric"].get("component") for s in
             q(f"sum by (component) (increase(app_stage_duration_seconds_count{{{sel}}}[{window_s}s]))")}
    offered = {s["metric"].get("component") for s in q(f"max by (component) (app_offered_cores{{{sel}}})")}
    for comp, migrable in comps.items():
        if comp not in stage:
            out.append((FAIL if "proactive" in policies(scenario) else WARN,
                        f"app_stage_duration_seconds{{component=\"{comp}\"}}: no series" + NO_LOAD))
        if migrable and comp not in offered:
            out.append((WARN, f"app_offered_cores{{component=\"{comp}\"}}: no series (migrable component)"))
    if comps and all(c in stage for c in comps):
        out.append((PASS, f"app_stage_duration_seconds: {len(comps)} components"))
    return out


def check(scenario, url, window_s=120, log=print):
    """Print the checks of every app; return the number of FAILs."""
    fails = 0
    for app in scenario["apps"]:
        log(f"== {app['name']} ({app['type']}, domain {app['domain']})")
        try:
            results = check_app(app, scenario, lambda e: query(url, e), window_s, log)
        except OSError as e:
            log(f"  {FAIL}  Prometheus at {url} not reachable: {e}")
            return 1
        for status, what in results:
            log(f"  {status}  {what}")
            fails += status == FAIL
    log(f"{'contract OK' if not fails else f'{fails} FAIL'}")
    return fails
