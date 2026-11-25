#!/usr/bin/env bash
# Verify that the three layers match the requested configuration.
# Usage: make verify EDGE=2 FOG=1 CLOUD=1   (the counts must match what was created)
set -u
cd "$(dirname "$0")/.."
export KUBECONFIG="$PWD/infra/.generated/kubeconfig-continuum.yaml"

EDGE=${EDGE:-1}; FOG=${FOG:-1}; CLOUD=${CLOUD:-1}
WORKERS=$((EDGE + FOG + CLOUD))
LINKS=$((WORKERS * (WORKERS - 1)))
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

while read -r node tier; do
  case "$tier" in
    edge)  c=1000000000; m=1073741824 ;;
    fog)   c=2000000000; m=2147483648 ;;
    cloud) c=4000000000; m=4294967296 ;;
    *)     c=-1; m=-1 ;;
  esac
  got=$(docker inspect -f '{{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}' "$node" 2>/dev/null)
  [ "$got" = "$c $m" ]; check "limits on $node ($tier): $got" $?
done < <(kubectl get nodes -l continuum/name -L continuum/tier --no-headers 2>/dev/null | awk '{print $1, $NF}')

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

echo "== link latency, median in ms (information only)"
python3 - <<'PYEOF'
import json, urllib.parse, urllib.request

DESIGN = {("edge", "edge"): 20, ("edge", "fog"): 10, ("cloud", "fog"): 40, ("cloud", "edge"): 50,
          ("fog", "fog"): 10, ("cloud", "cloud"): 2}
q = ("histogram_quantile(0.5, sum by (le, continuum_node, peer_node) "
     "(rate(netprobe_rtt_seconds_bucket[2m]))) * 1000")
url = "http://localhost:9090/api/v1/query?query=" + urllib.parse.quote(q)
rows = json.load(urllib.request.urlopen(url))["data"]["result"]
for s in sorted(rows, key=lambda s: (s["metric"]["continuum_node"], s["metric"]["peer_node"])):
    a, b = s["metric"]["continuum_node"], s["metric"]["peer_node"]
    key = tuple(sorted((a.split("-")[0], b.split("-")[0])))
    print("%-22s median %6.1f   design %s" % (a + " -> " + b, float(s["value"][1]), DESIGN.get(key, "?")))
PYEOF

echo
echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
