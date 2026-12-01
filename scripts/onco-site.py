#!/usr/bin/env python3
"""Print the onco-pipeline manifest of one hospital site (v0.7, two sites).

  onco-site.py <a|b> [manifest]   (default manifest: k8s/apps/onco-pipeline.yaml)

Derived from the single-site manifest, which stays the source of truth:
namespace apps -> hosp-<site> (created here), edge-1/fog-1 -> the site's
edge/fog (cloud-1 is shared), label site=<site> on every object and pod, and
site=<site> appended to OTEL_RESOURCE_ATTRIBUTES, so every onco_* series in
Prometheus carries the label `site` (resource_to_telemetry_conversion).
Aborts if the manifest no longer has the expected text.
"""
import os
import sys

# Site b runs a lighter analysis (2 s of CPU per study instead of 6): its fog has
# spare capacity to offer, so hospital a can negotiate for fog-2 as well as cloud-1.
# ANALYSIS_CPU_S in the environment overrides the per-site value.
SITES = {"a": {"edge": "edge-1", "fog": "fog-1", "cpu_s": "6"},
         "b": {"edge": "edge-3", "fog": "fog-2", "cpu_s": "2"}}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in SITES:
        sys.exit(f"ABORTED: usage: onco-site.py <{'|'.join(SITES)}> [manifest]")
    site = sys.argv[1]
    path = sys.argv[2] if len(sys.argv) > 2 else "k8s/apps/onco-pipeline.yaml"
    text = open(path).read()
    ns = f"hosp-{site}"

    def sub(old, new, count):
        nonlocal text
        n = text.count(old)
        if n != count:
            sys.exit(f"ABORTED: expected {count} x {old!r} in {path}, found {n}")
        text = text.replace(old, new)

    # objects without labels (ConfigMap, Services), then the labelled ones
    sub("namespace: apps }", f"namespace: {ns}, labels: {{ site: {site} }} }}", 3)
    sub("namespace: apps,", f"namespace: {ns},", 6)
    # Deployment labels and pod template labels
    sub("part-of: onco }", f"part-of: onco, site: {site} }}", 12)
    sub("continuum/name: edge-1 }", f"continuum/name: {SITES[site]['edge']} }}", 1)
    sub("continuum/name: fog-1 }", f"continuum/name: {SITES[site]['fog']} }}", 4)
    cpu_s = os.environ.get("ANALYSIS_CPU_S") or SITES[site]["cpu_s"]
    float(cpu_s)                                    # must be a number
    sub('{ name: ANALYSIS_CPU_S, value: "6" }', f'{{ name: ANALYSIS_CPU_S, value: "{cpu_s}" }}', 1)
    sub('"k8s.node.name=$(K8S_NODE_NAME)"', f'"k8s.node.name=$(K8S_NODE_NAME),site={site}"', 5)
    if "namespace: apps" in text or ("fog-1 }" in text and site != "a"):
        sys.exit("ABORTED: leftover single-site text")
    print(f"apiVersion: v1\nkind: Namespace\nmetadata: {{ name: {ns}, labels: {{ site: {site} }} }}\n---")
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
