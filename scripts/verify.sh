#!/usr/bin/env bash
# Verify that the three layers match the requested topology.
# Usage: make verify FOG=2 EDGE_PER_FOG=2 CLOUD=1   (same values used to create the cluster)
#        python3 -m macon verify scenarios/<x>.yaml   (a scenario's nodes, limits and design RTTs)
# Optional environment (set by `macon verify`; without them the macon/infra/defaults.py defaults apply):
#   DESIGN_LINKS_JSON  {"<relation>": rtt_ms, ...}  design RTT per link relation
#   DESIGN_NODES_JSON  {"<node>": {"tier", "parent", "cpus", "memory_mb", ...}, ...}  expected workers
#   MACON_HOME         the workspace (its infra/.generated kubeconfig and compose project);
#                      default: the repo root of this script (a git checkout)
set -u
cd "${MACON_HOME:-$(dirname "$0")/..}"
export KUBECONFIG="$PWD/infra/.generated/kubeconfig-continuum.yaml"
export DESIGN_LINKS_JSON=${DESIGN_LINKS_JSON:-}
export DESIGN_NODES_JSON=${DESIGN_NODES_JSON:-}

FOG=${FOG:-1}; EDGE_PER_FOG=${EDGE_PER_FOG:-1}; CLOUD=${CLOUD:-1}
EDGE=$((FOG * EDGE_PER_FOG))
if [ -n "$DESIGN_NODES_JSON" ]; then   # counts from the explicit node list (any hierarchy)
  read -r EDGE FOG CLOUD < <(python3 -c '
import json, os
n = json.loads(os.environ["DESIGN_NODES_JSON"])
print(*[sum(1 for v in n.values() if v["tier"] == t) for t in ("edge", "fog", "cloud")])')
fi
WORKERS=$((EDGE + FOG + CLOUD))
LINKS=$((WORKERS * (WORKERS - 1)))
export LINKS
PASS=0; FAIL=0

check() {  # <description> <exit code of the test>
  if [ "$2" -eq 0 ]; then echo "PASS  $1"; PASS=$((PASS + 1)); else echo "FAIL  $1"; FAIL=$((FAIL + 1)); fi
}

prom() {   # integer value of a PromQL expression (0 if empty)
  curl -s -G localhost:9090/api/v1/query --data-urlencode "query=$1" | python3 -c '
import json, sys
r = json.load(sys.stdin)["data"]["result"]
print(int(float(r[0]["value"][1])) if r else 0)'
}

wait_prom() {  # <expr> <expected> <description>; retries for up to 2 minutes
  local got=0
  for _ in $(seq 1 12); do
    got=$(prom "$1" 2>/dev/null || echo 0)
    [ "$got" = "$2" ] && break
    sleep 10
  done
  [ "$got" = "$2" ]; check "$3 (got $got, expected $2)" $?
}

if [ -n "$DESIGN_NODES_JSON" ]; then
  echo "Topology (from DESIGN_NODES_JSON): $FOG fog, $EDGE edge, $CLOUD cloud = $WORKERS workers, $LINKS directed links"
else
  echo "Topology: $FOG fog, $EDGE_PER_FOG edge per fog ($EDGE edge), $CLOUD cloud = $WORKERS workers, $LINKS directed links"
fi

echo "== management plane"
curl -s localhost:9090/-/ready | grep -q Ready; check "Prometheus ready" $?
curl -s localhost:3000/api/health | grep -q ok; check "Grafana healthy" $?
[ "$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q ejabberd)" 2>/dev/null)" = "healthy" ]; check "ejabberd healthy" $?

echo "== plane under test"
[ "$(kubectl get nodes --no-headers 2>/dev/null | awk '$2 != "Ready"' | wc -l)" -eq 0 ]; check "all nodes Ready" $?
for t in edge:$EDGE fog:$FOG cloud:$CLOUD; do
  tier=${t%%:*}; want=${t##*:}
  got=$(kubectl get nodes -l continuum/tier=$tier --no-headers 2>/dev/null | wc -l)
  [ "$got" -eq "$want" ]; check "$tier nodes (got $got, expected $want)" $?
done

# Expected edge -> parent pairs and per-node limits ("<name> <nano cpus> <memory bytes>")
if [ -n "$DESIGN_NODES_JSON" ]; then
  PARENTS=$(python3 -c '
import json, os
for k, v in json.loads(os.environ["DESIGN_NODES_JSON"]).items():
    if v["tier"] == "edge":
        print(k, v["parent"])')
  LIMITS=$(python3 -c '
import json, os
for k, v in json.loads(os.environ["DESIGN_NODES_JSON"]).items():
    print(k, int(round(v["cpus"] * 1e9)), int(v["memory_mb"]) * 1048576)')
else
  PARENTS=$(for i in $(seq 1 "$EDGE"); do echo "edge-$i fog-$(( (i - 1) / EDGE_PER_FOG + 1 ))"; done)
  LIMITS=""
fi
while read -r name want; do
  [ -n "$name" ] || continue
  got=$(kubectl get nodes -l "continuum/name=$name" -L continuum/parent --no-headers 2>/dev/null | awk '{print $NF}')
  [ "$got" = "$want" ]; check "$name hangs from $want (got ${got:-none})" $?
done <<< "$PARENTS"

while read -r node tier name; do
  want=$(echo "$LIMITS" | awk -v n="$name" '$1 == n {print $2, $3}')
  if [ -z "$want" ]; then
    case "$tier" in
      edge)  want="1000000000 1073741824" ;;
      fog)   want="2000000000 2147483648" ;;
      cloud) want="4000000000 4294967296" ;;
      *)     want="-1 -1" ;;
    esac
  fi
  got=$(docker inspect -f '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}' "$node" 2>/dev/null)
  [ "$got" = "$want" ]; check "limits on $node ($name, $tier): $got (expected $want)" $?
done < <(kubectl get nodes -l continuum/name -L continuum/tier,continuum/name --no-headers 2>/dev/null | awk '{print $1, $(NF-1), $NF}')

kubectl get node k3d-continuum-server-0 -o jsonpath='{.spec.taints[*].key}' 2>/dev/null | grep -q control-plane; check "control plane tainted" $?
SYS=$(kubectl -n kube-system get pods -o custom-columns=NAME:.metadata.name,NODE:.spec.nodeName --no-headers 2>/dev/null | grep -E '^(coredns|metrics-server|local-path-provisioner)')
on_cp=$(echo "$SYS" | grep -c k3d-continuum-server-0)
total=$(echo "$SYS" | grep -c .)
[ "$total" -eq 3 ] && [ "$on_cp" -eq 3 ]; check "system pods on the control plane (got $on_cp of $total, expected 3 of 3)" $?

for app in otel-agent netprobe; do
  got=$(kubectl -n observability get pods -l app=$app --no-headers 2>/dev/null | grep -c Running)
  [ "$got" -eq "$WORKERS" ]; check "$app pods Running (got $got, expected $WORKERS)" $?
done

for node in $(kubectl get nodes -l continuum/name -o name 2>/dev/null | sed 's|node/||'); do
  got=$(docker run --rm --network "container:$node" --cap-add NET_ADMIN nicolaka/netshoot tc qdisc show dev eth0 2>/dev/null | grep -c netem)
  [ "$got" -eq $((WORKERS - 1)) ]; check "netem rules on $node (got $got, expected $((WORKERS - 1)))" $?
done

echo "== applications"
read -r phase node < <(kubectl -n apps get pods -l app=qos-app --field-selector=status.phase=Running -o custom-columns=P:.status.phase,N:.spec.nodeName --no-headers 2>/dev/null | head -1)
[ "${phase:-}" = "Running" ]; check "qos-app Running" $?
kubectl get nodes -l continuum/name=edge-1 -o name 2>/dev/null | grep -q "node/${node:-none}"; check "qos-app runs on edge-1 (node ${node:-none})" $?

echo "== metrics (each check waits up to 2 minutes)"
kubectl -n apps run vcurl --rm -i --restart=Never --image=curlimages/curl -- \
  sh -c 'for i in 1 2 3 4 5 6 7 8 9 10; do curl -s -o /dev/null "qos-app:8080/work?cpu_ms=20"; sleep 0.2; done' >/dev/null 2>&1
wait_prom 'count(count by (continuum_node) (k8s_node_memory_usage_bytes{continuum_node!=""}))' "$WORKERS" "node metrics per logical node"
wait_prom 'count(count by (continuum_node, peer_node) (netprobe_rtt_seconds_count))' "$LINKS" "network probe links"
wait_prom 'count(count by (continuum_node) (app_requests_total{continuum_node="edge-1"}))' 1 "QoS app metrics labelled edge-1"

echo "== link latency vs design (median, tolerance max(6 ms, 25%))"
sleep 60   # let the probe collect samples
LAT=$(python3 - <<'PYEOF'
import json, os, subprocess, urllib.parse, urllib.request

# Design RTT in ms by relation. Default: keep in sync with LINK_PROFILES in macon/infra/defaults.py;
# `macon verify` passes the scenario's effective values in DESIGN_LINKS_JSON.
DESIGN = {"edge-fog-same": 10, "edge-fog-other": 30, "edge-edge-same": 20, "edge-edge-other": 40,
          "fog-fog": 20, "cloud-fog": 40, "cloud-edge": 50, "cloud-cloud": 2}
DESIGN.update(json.loads(os.environ.get("DESIGN_LINKS_JSON") or "{}"))

out = subprocess.run(["kubectl", "get", "nodes", "-l", "continuum/name", "-o", "json"],
                     capture_output=True, text=True).stdout
info = {}
for n in json.loads(out)["items"]:
    lab = n["metadata"]["labels"]
    info[lab["continuum/name"]] = (lab.get("continuum/tier", ""), lab.get("continuum/parent", ""))


def group(name):
    tier, parent = info[name]
    return parent if tier == "edge" else (name if tier == "fog" else "")


def design(a, b):
    key = "-".join(sorted((info[a][0], info[b][0])))
    if key in ("edge-edge", "edge-fog"):
        key += "-same" if group(a) == group(b) else "-other"
    return DESIGN.get(key)


q = ("histogram_quantile(0.5, sum by (le, continuum_node, peer_node) "
     "(rate(netprobe_rtt_seconds_bucket[2m]))) * 1000")
url = "http://localhost:9090/api/v1/query?query=" + urllib.parse.quote(q)
rows = json.load(urllib.request.urlopen(url))["data"]["result"]

ok = 0
for s in sorted(rows, key=lambda s: (s["metric"]["continuum_node"], s["metric"]["peer_node"])):
    a, b = s["metric"]["continuum_node"], s["metric"]["peer_node"]
    med = float(s["value"][1])
    want = design(a, b)
    good = want is not None and abs(med - want) <= max(6, 0.25 * want)
    ok += good
    print("%-4s %-22s median %6.1f   design %s" % ("ok" if good else "OUT", a + " -> " + b, med, want))
print("OUT=%d" % (int(os.environ["LINKS"]) - ok))
PYEOF
)
echo "$LAT" | grep -v '^OUT='
out=$(echo "$LAT" | grep '^OUT=' | cut -d= -f2)
[ "${out:-1}" -eq 0 ]; check "all $LINKS links within tolerance of the design (out of tolerance: ${out:-?})" $?

echo
echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
