"""Pluggable metric source and actuator of the agent.

MetricSource: runs the queries of metrics.conf. Default: Prometheus HTTP API
  (PROMETHEUS_URL). Another source implements `query` with the same result shape.
Actuator: moves one component to a logical node. Default: patch the
  Deployment's nodeSelector to <node-name label>: <target> and wait for the
  rollout. Select others with METRIC_SOURCE / ACTUATOR = "package.module:Class".
"""
import asyncio
import time

import httpx
from kubernetes import client


class MetricSource:
    """Interface. `settings` is agentconf.metric_source(env)."""

    def __init__(self, settings):
        self.settings = settings

    async def query(self, metrics):
        """{name: [{"metric": {label: value}, "value": "<number>"}] | None} for each
        name of metrics ({name: {"query": ...}}); None = the query failed."""
        raise NotImplementedError


class PrometheusSource(MetricSource):
    async def query(self, metrics):
        names = list(metrics)
        url = f"{self.settings['url']}/api/v1/query"
        async with httpx.AsyncClient(timeout=self.settings["timeout_s"]) as http:
            responses = await asyncio.gather(
                *[http.get(url, params={"query": metrics[n]["query"]}) for n in names],
                return_exceptions=True)
        out = {}
        for name, res in zip(names, responses):
            try:
                if isinstance(res, Exception):
                    raise res
                res.raise_for_status()
                out[name] = [{"metric": r["metric"], "value": r["value"][1]}
                             for r in res.json().get("data", {}).get("result", [])]
            except Exception as e:
                print(f"[Monitor] ⚠️  Error en '{name}': {e!r}")
                out[name] = None
        return out


class Actuator:
    """Interface. `settings` is agentconf.actuator(env)."""

    def __init__(self, settings):
        self.settings = settings

    def move(self, namespace, spec, target, target_info, timeout_s):
        """Move the component `spec` ({deployment, selector, ...}) of `namespace`
        to logical node `target` (inventory entry `target_info`, with k8s_name).
        Blocking. Returns (ok, ready_s, seconds)."""
        raise NotImplementedError


def is_ready(pod):
    return any(c.type == "Ready" and c.status == "True" for c in (pod.status.conditions or []))


class NodeSelectorActuator(Actuator):
    def wait_for_rollout(self, namespace, selector, target_k8s_name, started, timeout_s):
        """(ok, ready_s): ok when exactly one pod remains, Ready, on the target node.

        ready_s = seconds until a pod on the target was Ready (the app serves
        again); the old pod keeps draining its queue for a while after that.
        """
        core = client.CoreV1Api()
        deadline = time.monotonic() + timeout_s
        ready_s = None
        while time.monotonic() < deadline:
            pods = core.list_namespaced_pod(namespace=namespace, label_selector=selector).items
            new = [p for p in pods if p.spec.node_name == target_k8s_name
                   and p.metadata.deletion_timestamp is None and is_ready(p)]
            if new and ready_s is None:
                ready_s = time.monotonic() - started
            if len(pods) == 1 and new:
                return True, ready_s
            time.sleep(1)
        return False, ready_s

    def move(self, namespace, spec, target, target_info, timeout_s):
        apps = client.AppsV1Api()
        dep = apps.read_namespaced_deployment(spec["deployment"], namespace)
        # Remove any other pinning key, then pin by logical node name.
        # (A dict body is sent as a strategic merge patch; null deletes a key.)
        selector = {k: None for k in (dep.spec.template.spec.node_selector or {})}
        selector[self.settings["node_label"]] = target
        started = time.monotonic()
        apps.patch_namespaced_deployment(
            name=spec["deployment"], namespace=namespace,
            body={"spec": {"template": {"spec": {"nodeSelector": selector}}}})
        ok, ready_s = self.wait_for_rollout(namespace, spec["selector"], target_info["k8s_name"],
                                            started, timeout_s)
        return ok, ready_s, time.monotonic() - started


METRIC_SOURCES = {"prometheus": PrometheusSource}
ACTUATORS = {"nodeselector": NodeSelectorActuator}
