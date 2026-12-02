#!/usr/bin/env bash
# Stage 1 of an experiment: put the testbed in a known state and start the agent.
#   RUN       run id (required): results go to results/<RUN>/
#   POLICY    policy file in agent/policies/ without .py, or "passive" (default)
#   PARAMS    JSON object with the policy params (default {})
#   APP_NODE  logical node where the app starts (default edge-1)
# Usage: make experiment-prepare RUN=exp001 POLICY=legacy/threshold PARAMS='{"p95_ms_max": 300}'
set -euo pipefail
cd "$(dirname "$0")/.."

RUN=${RUN:-}
POLICY=${POLICY:-passive}
PARAMS=${PARAMS:-"{}"}
APP_NODE=${APP_NODE:-edge-1}
export KUBECONFIG=$PWD/infra/.generated/kubeconfig-continuum.yaml
NS=apps
DEPLOY=qos-app
QUIET_RPS=0.1          # app considered idle below this request rate
QUIET_TIMEOUT_S=180
NODE_IDLE_CORES=0.15   # every node below this CPU (idle nodes use ~0.02-0.04)
IDLE_CHECKS=3           # consecutive idle checks, 5 s apart (= one 15 s rate window)
AGENT_TIMEOUT_S=90

fail() { echo "ABORTED: $*" >&2; exit 1; }
step() { echo "--- $*"; }

# 1. Preconditions -----------------------------------------------------------
step "checks"
[[ $RUN =~ ^[A-Za-z0-9._-]+$ ]] || fail "RUN must be set and use only letters, digits, . _ - (got '$RUN')"
[ ! -e "results/$RUN" ] || fail "results/$RUN already exists: choose another RUN"
[ -f "$KUBECONFIG" ] || fail "no kubeconfig: run 'make cluster-up'"
kubectl get nodes >/dev/null 2>&1 || fail "cluster not reachable: run 'make cluster-up'"
kubectl -n "$NS" get deploy "$DEPLOY" >/dev/null 2>&1 || fail "deployment $NS/$DEPLOY not found: run 'make apps-up'"
[ -f workloads/.generated/kubeconfig-macon-agent.yaml ] || fail "no agent kubeconfig: run 'make apps-up'"
[ -n "$(kubectl get nodes -l "continuum/name=$APP_NODE" -o name)" ] || fail "no node with continuum/name=$APP_NODE"
curl -sf localhost:9090/-/ready >/dev/null || fail "Prometheus not ready: run 'make up'"
if [ "$POLICY" = "passive" ]; then
  POLICY_FILE=""
else
  [ -f "agent/policies/$POLICY.py" ] || fail "agent/policies/$POLICY.py not found"
  POLICY_FILE=$POLICY
fi
CONF=$(POLICY_FILE="$POLICY_FILE" PARAMS="$PARAMS" python3 -c '
import json, os
params = json.loads(os.environ["PARAMS"])
assert isinstance(params, dict), "PARAMS must be a JSON object"
print(json.dumps({"policy": os.environ["POLICY_FILE"], "params": params}))
') || fail "PARAMS is not a valid JSON object: $PARAMS"
[ -n "$CONF" ] || fail "empty policy.conf content"
echo "run=$RUN policy=$POLICY params=$PARAMS app_node=$APP_NODE"

# 2. Clean state (identical before every run, so runs are comparable) ----------
step "stopping load and agent"
kubectl -n "$NS" delete job k6-load --ignore-not-found --cascade=foreground --wait=true >/dev/null
docker compose --profile agent stop agent >/dev/null 2>&1 || true

# Always a fresh app pod on the start node: the nodeSelector and a per-run
# annotation change together, so there is exactly one rollout even if the app
# was already there (no queue, cache or warm-up carried over from the last run).
step "fresh $DEPLOY pod on $APP_NODE"
kubectl -n "$NS" patch deploy "$DEPLOY" --type strategic -p "{\"spec\":{\"template\":{
  \"metadata\":{\"annotations\":{\"macon/run\":\"$RUN\"}},
  \"spec\":{\"nodeSelector\":{\"continuum/name\":\"$APP_NODE\"}}}}}" >/dev/null
kubectl -n "$NS" rollout status deploy/"$DEPLOY" --timeout=180s >/dev/null
WANT=$(kubectl get nodes -l "continuum/name=$APP_NODE" -o jsonpath='{.items[0].metadata.name}')
# rollout status returns while the old pod is still terminating: wait until the
# only pod left in the namespace is the new one, Ready, on the start node.
deadline=$((SECONDS + 120))
until [ "$(kubectl -n "$NS" get pods -o jsonpath='{range .items[*]}{.spec.nodeName}:{.status.conditions[?(@.type=="Ready")].status}:{.metadata.annotations.macon/run} {end}')" = "$WANT:True:$RUN " ]; do
  [ $SECONDS -lt $deadline ] || fail "$DEPLOY not alone and Ready on $WANT ($APP_NODE) after 120s"
  sleep 2
done

# Idle: no requests to the app and every node near its baseline CPU, for
# IDLE_CHECKS consecutive checks (one rate window), so the load of the previous
# run (and its draining pods) is gone from the metrics too.
step "waiting until the app and all nodes are idle"
deadline=$((SECONDS + QUIET_TIMEOUT_S)); ok=0
while [ $ok -lt $IDLE_CHECKS ]; do
  BASELINE=$(python3 - <<'PY'
import json, urllib.parse, urllib.request
def q(expr):
    u = "http://localhost:9090/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    return json.load(urllib.request.urlopen(u, timeout=10))["data"]["result"]
rps = q("sum(rate(app_requests_total[15s]))")
cpu = {r["metric"]["continuum_node"]: round(float(r["value"][1]), 3)
       for r in q("k8s_node_cpu_utilization_ratio") if r["metric"].get("continuum_node")}
print(json.dumps({"app_rps": round(float(rps[0]["value"][1]), 3) if rps else 0.0, "node_cpu_cores": cpu}))
PY
)
  if python3 -c "
import json, sys
b = json.loads(sys.argv[1])
sys.exit(0 if b['app_rps'] < $QUIET_RPS and b['node_cpu_cores'] and max(b['node_cpu_cores'].values()) < $NODE_IDLE_CORES else 1)" "$BASELINE"; then
    ok=$((ok + 1))
  else
    ok=0
  fi
  [ $SECONDS -lt $deadline ] || fail "not idle after ${QUIET_TIMEOUT_S}s: $BASELINE"
  [ $ok -ge $IDLE_CHECKS ] || sleep 5
done
APP_POD=$(kubectl -n "$NS" get pods -l app="$DEPLOY" -o jsonpath='{.items[0].metadata.name}')
echo "idle: $BASELINE"

# 3. Policy and agent ----------------------------------------------------------
step "policy.conf"
printf '%s\n' "$CONF" > agent/policy.conf
cat agent/policy.conf

step "manifest (code and configuration of this run)"
mkdir -p "results/$RUN"
RUN="$RUN" POLICY="$POLICY" PARAMS="$PARAMS" APP_NODE="$APP_NODE" NS="$NS" DEPLOY="$DEPLOY" \
BASELINE="$BASELINE" APP_POD="$APP_POD" \
python3 - <<'PY'
import datetime, json, os, subprocess
e = os.environ
git = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True).stdout.strip()
status = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True).stdout
dirty = [line[3:] for line in status.splitlines() if line]   # "XY path": keep the leading space
num = lambda k: int(e[k]) if e.get(k, "").isdigit() else None
manifest = {
    "run_id": e["RUN"],
    "created_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    "git": {"sha": git("rev-parse", "HEAD"), "dirty": bool(dirty), "dirty_files": dirty},
    "policy": {"name": e["POLICY"], "params": json.loads(e["PARAMS"])},
    "app": {"namespace": e["NS"], "deployment": e["DEPLOY"], "start_node": e["APP_NODE"],
            "pod": e["APP_POD"]},
    "baseline": json.loads(e["BASELINE"]),   # state checked right before the run
    "topology": {"fog": num("FOG"), "edge_per_fog": num("EDGE_PER_FOG"),
                 "cloud": num("CLOUD"), "ram_budget_mb": num("RAM_BUDGET_MB")},
}
assert manifest["git"]["sha"], "no git SHA"
path = os.path.join("results", e["RUN"], "manifest.json")
json.dump(manifest, open(path, "w"), indent=1)
print(f"{path}: sha={manifest['git']['sha'][:7]} dirty={manifest['git']['dirty']}")
PY

step "starting the agent (RUN_ID=$RUN)"
RUN_ID=$RUN docker compose --profile agent up -d --build --force-recreate agent >/dev/null 2>&1 ||
  fail "could not start the agent: run 'make agent-up' to see the error"
EVENTS=results/$RUN/events.jsonl
deadline=$((SECONDS + AGENT_TIMEOUT_S))
until [ -f "$EVENTS" ] && grep -q '"kind": "kubeconfig_loaded"' "$EVENTS" &&
      grep -q "\"kind\": \"policy_changed\", \"policy\": \"$POLICY\"" "$EVENTS"; do
  [ $SECONDS -lt $deadline ] || fail "agent not ready after ${AGENT_TIMEOUT_S}s: see 'make agent-logs'"
  sleep 2
done
echo "READY: run=$RUN policy=$POLICY app on $APP_NODE, events in $EVENTS"
