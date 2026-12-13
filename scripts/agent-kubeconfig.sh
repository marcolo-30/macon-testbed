#!/usr/bin/env bash
# Write the MACON agent kubeconfig (ServiceAccount token, least privilege).
# Called by macon/workloads.py (make apps-up) after applying k8s/apps/macon-agent-rbac.yaml.
#   $1 admin kubeconfig   $2 output file   $3 namespace of the ServiceAccount (default apps;
#   scripts/mas-agents.sh passes hosp-a / hosp-b)
# The API address is the one reachable from the macon_default network.
# The token is never printed: it goes from kubectl to the file through stdin.
set -euo pipefail
ADMIN=$1
OUT=$2
NS=${3:-apps}
SERVER=${AGENT_KUBE_SERVER:-https://k3d-continuum-serverlb:6443}

for _ in $(seq 1 30); do
  [ -n "$(kubectl --kubeconfig "$ADMIN" -n "$NS" get secret macon-agent-token -o jsonpath='{.data.token}')" ] && break
  sleep 1
done

mkdir -p "$(dirname "$OUT")"
umask 077
kubectl --kubeconfig "$ADMIN" -n "$NS" get secret macon-agent-token -o json |
SERVER="$SERVER" NS="$NS" python3 -c '
import base64, json, os, sys
data = json.load(sys.stdin).get("data", {})
token = base64.b64decode(data.get("token", "")).decode()
ca = data.get("ca.crt", "")
if not token or not ca:
    sys.exit("ABORTED: macon-agent-token has no token/ca.crt yet")
cfg = {
    "apiVersion": "v1", "kind": "Config", "current-context": "macon-agent",
    "clusters": [{"name": "continuum", "cluster": {"server": os.environ["SERVER"],
                                                   "certificate-authority-data": ca}}],
    "users": [{"name": "macon-agent", "user": {"token": token}}],
    "contexts": [{"name": "macon-agent", "context": {"cluster": "continuum", "user": "macon-agent",
                                                     "namespace": os.environ["NS"]}}],
}
json.dump(cfg, sys.stdout, indent=1)   # JSON is valid YAML for kubeconfig loaders
print()
' > "$OUT.tmp"
[ -s "$OUT.tmp" ] || { rm -f "$OUT.tmp"; echo "ABORTED: empty agent kubeconfig" >&2; exit 1; }
mv "$OUT.tmp" "$OUT"
echo "agent kubeconfig: $OUT (server $SERVER, namespace $NS)"
