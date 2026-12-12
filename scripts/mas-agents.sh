#!/usr/bin/env bash
# MAS experiment: prepare agent-a, agent-b (one per hospital site) and agent-cloud.
# agent-cloud manages no app: it monitors cloud-1 (and offers it with Contract Net on);
# its policy is always passive, so its Analyze/Plan/Execute do nothing.
# For each site s in "a b" (namespace hosp-s, created by the site deployment):
#   - applies k8s/apps/macon-agent-rbac-hosp-s.yaml (least-privilege ServiceAccount)
#   - writes workloads/.generated/kubeconfig-macon-agent-s.yaml (never printed)
#   - registers the XMPP account AGENT_<S>_USER (default agent_s) in XMPP_DOMAIN
#   - writes agent/policy-s.conf (POLICY + PARAMS, hot-reloaded by a running agent)
# Usage: scripts/mas-agents.sh            prepare (POLICY default qos_threshold, PARAMS default {})
#        scripts/mas-agents.sh delete     remove the RBAC objects, kubeconfigs and policy-s.conf
# Starting/stopping the containers is done by make mas-up / mas-stop.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] && set -a && . ./.env && set +a

ADMIN=$PWD/infra/.generated/kubeconfig-continuum.yaml
D=${XMPP_DOMAIN:-macon.local}
POLICY=${POLICY:-legacy/qos_threshold}
PARAMS=${PARAMS:-"{}"}
SITES="a b"

fail() { echo "ABORTED: $*" >&2; exit 1; }
k() { kubectl --kubeconfig "$ADMIN" "$@"; }

if [ "${1:-}" = "delete" ]; then
  for s in $SITES; do
    k delete -f "k8s/apps/macon-agent-rbac-hosp-$s.yaml" --ignore-not-found >/dev/null 2>&1 || true
    rm -f "workloads/.generated/kubeconfig-macon-agent-$s.yaml" "agent/policy-$s.conf"
    echo "site $s: agent RBAC, kubeconfig and policy-$s.conf removed"
  done
  k delete -f k8s/apps/macon-agent-rbac-cloud.yaml --ignore-not-found >/dev/null 2>&1 || true
  rm -f workloads/.generated/kubeconfig-macon-agent-cloud.yaml agent/policy-cloud.conf
  echo "cloud: agent RBAC, kubeconfig and policy-cloud.conf removed"
  exit 0
fi

# Checks first: nothing is written unless every site is ready.
[ -f "$ADMIN" ] || fail "no kubeconfig: run 'make cluster-up'"
k get nodes >/dev/null 2>&1 || fail "cluster not reachable: run 'make cluster-up'"
docker compose exec -T ejabberd ejabberdctl status >/dev/null 2>&1 || fail "ejabberd not running: run 'make up'"
for s in $SITES; do
  k get namespace "hosp-$s" >/dev/null 2>&1 || fail "namespace hosp-$s not found: deploy site $s first"
  k -n "hosp-$s" get deploy onco-analysis >/dev/null 2>&1 || fail "deployment hosp-$s/onco-analysis not found"
done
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
[ -n "$CONF" ] || fail "empty policy conf content"

for s in $SITES; do
  S=${s^^}
  user_var=AGENT_${S}_USER
  pass_var=AGENT_${S}_PASSWORD
  user=${!user_var:-agent_$s}
  echo "--- site $s (namespace hosp-$s, JID $user@$D)"
  k apply -f "k8s/apps/macon-agent-rbac-hosp-$s.yaml" >/dev/null
  ./scripts/agent-kubeconfig.sh "$ADMIN" "workloads/.generated/kubeconfig-macon-agent-$s.yaml" "hosp-$s"
  # The password goes to ejabberdctl as an argument and is never echoed.
  docker compose exec -T ejabberd ejabberdctl register "$user" "$D" "${!pass_var:-change-me}" 2>&1 |
    grep -v "already registered" || true
  printf '%s\n' "$CONF" > "agent/policy-$s.conf"
  echo "agent/policy-$s.conf: $CONF"
done
user=${AGENT_CLOUD_USER:-agent_cloud}
echo "--- cloud (namespace macon-cloud, JID $user@$D, monitor only)"
k apply -f k8s/apps/macon-agent-rbac-cloud.yaml >/dev/null
./scripts/agent-kubeconfig.sh "$ADMIN" workloads/.generated/kubeconfig-macon-agent-cloud.yaml macon-cloud
docker compose exec -T ejabberd ejabberdctl register "$user" "$D" "${AGENT_CLOUD_PASSWORD:-change-me}" 2>&1 |
  grep -v "already registered" || true
printf '%s\n' '{"policy": "", "params": {}}' > agent/policy-cloud.conf
echo "agent/policy-cloud.conf: passive"
echo "READY: start the agents with 'make mas-up' (MAS_COORD=1 for Contract Net)"
