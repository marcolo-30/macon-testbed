#!/usr/bin/env bash
# Run one k6 load against the QoS app from a profile + seed, and keep its data.
#   PROFILE  loadgen/profiles/<PROFILE>.json (default ramp)
#   SEED     integer (default 1): same PROFILE + SEED -> same load
#   RUN      if set, files go to results/<RUN>/ (else to a temporary folder)
# Files: load-schedule.json, k6.log, k6-summary.json, load.json (times, status)
set -euo pipefail
cd "$(dirname "$0")/.."

PROFILE=${PROFILE:-ramp}
SEED=${SEED:-1}
RUN=${RUN:-}
export KUBECONFIG=$PWD/infra/.generated/kubeconfig-continuum.yaml
NS=apps
JOB=k6-load
K6_IMAGE=grafana/k6@sha256:3d8e5c7f1d53ec59408c2ffbd9943602a0985ffcbd4a2430ec00f3ffca89796e   # k6 v2.4.0

fail() { echo "ABORTED: $*" >&2; exit 1; }

[[ $SEED =~ ^[0-9]+$ ]] || fail "SEED must be a non-negative integer (got '$SEED')"
kubectl -n "$NS" get deploy qos-app >/dev/null 2>&1 || fail "deployment $NS/qos-app not found: run 'make apps-up'"
if [ -n "$RUN" ]; then
  [[ $RUN =~ ^[A-Za-z0-9._-]+$ ]] || fail "RUN uses only letters, digits, . _ -"
  OUT=results/$RUN
  mkdir -p "$OUT"
  [ ! -e "$OUT/load.json" ] || fail "$OUT already has a load: choose another RUN"
else
  OUT=$(mktemp -d)
fi

# 1. Schedule
./scripts/loadgen-schedule.py --profile "$PROFILE" --seed "$SEED" > "$OUT/load-schedule.json" ||
  fail "could not build the schedule"
[ -s "$OUT/load-schedule.json" ] || fail "empty schedule"
read -r DUR PEAK < <(python3 -c 'import json,sys; s=json.load(open(sys.argv[1])); print(s["duration_s"], s["peak_rate"])' "$OUT/load-schedule.json")
echo "--- load: profile=$PROFILE seed=$SEED duration=${DUR}s peak=${PEAK} req/s -> $OUT"

# 2. Script + schedule as a ConfigMap, then the Job (control plane, outside the nodes under test)
# Wait until the previous Job and its pods are gone, so the waits below only see the new pod.
kubectl -n "$NS" delete job "$JOB" --ignore-not-found --cascade=foreground --wait=true >/dev/null
kubectl -n "$NS" create configmap "$JOB" --from-file=load.js=loadgen/load.js \
  --from-file=schedule.json="$OUT/load-schedule.json" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl apply -f - >/dev/null <<EOF
apiVersion: batch/v1
kind: Job
metadata: { name: $JOB, namespace: $NS, labels: { app: k6-load } }
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 3600
  template:
    metadata: { labels: { app: k6-load } }
    spec:
      restartPolicy: Never
      nodeSelector: { node-role.kubernetes.io/control-plane: "true" }
      tolerations:
        - { key: node-role.kubernetes.io/control-plane, operator: Exists, effect: NoSchedule }
      containers:
        - name: k6
          image: $K6_IMAGE
          args: ["run", "--quiet", "/scripts/load.js"]
          volumeMounts: [{ name: scripts, mountPath: /scripts }]
      volumes:
        - name: scripts
          configMap: { name: $JOB }
EOF

trap 'echo; echo "Log stopped. The load keeps running: make load-stop"; exit 130' INT
until [ -n "$(kubectl -n "$NS" get pods -l job-name=$JOB -o name)" ]; do sleep 1; done
kubectl -n "$NS" wait --for=condition=Ready pod -l job-name=$JOB --timeout=120s >/dev/null ||
  fail "k6 pod not ready: kubectl -n $NS describe pod -l job-name=$JOB"
echo "--- running (about ${DUR}s); Ctrl+C stops only this log"

# 3. Wait, then collect
kubectl -n "$NS" logs -f job/$JOB > "$OUT/k6.log" 2>&1 || true
kubectl -n "$NS" wait --for=condition=complete job/$JOB --timeout=60s >/dev/null 2>&1 &&
  STATUS=Complete || STATUS=Failed
POD=$(kubectl -n "$NS" get pods -l job-name=$JOB -o jsonpath='{.items[0].metadata.name}')
STARTED=$(kubectl -n "$NS" get pod "$POD" -o jsonpath='{.status.containerStatuses[0].state.terminated.startedAt}')
FINISHED=$(kubectl -n "$NS" get pod "$POD" -o jsonpath='{.status.containerStatuses[0].state.terminated.finishedAt}')
grep '^K6_SUMMARY ' "$OUT/k6.log" | sed 's/^K6_SUMMARY //' > "$OUT/k6-summary.json" || true

PROFILE="$PROFILE" SEED="$SEED" STATUS="$STATUS" STARTED="$STARTED" FINISHED="$FINISHED" \
K6_IMAGE="$K6_IMAGE" python3 - "$OUT" <<'PY'
import json, os, sys
out = sys.argv[1]
e = os.environ
load = {"profile": e["PROFILE"], "seed": int(e["SEED"]), "job_status": e["STATUS"],
        "started_utc": e["STARTED"], "finished_utc": e["FINISHED"], "k6_image": e["K6_IMAGE"]}
json.dump(load, open(os.path.join(out, "load.json"), "w"), indent=1)
path = os.path.join(out, "k6-summary.json")
if os.path.getsize(path) == 0:
    print("WARNING: no k6 summary found in k6.log")
    sys.exit(0)
m = json.load(open(path))["metrics"]
v = lambda name, key: m.get(name, {}).get("values", {}).get(key)
d = "http_req_duration"
print(f"requests={v('iterations', 'count')} dropped={v('dropped_iterations', 'count') or 0} "
      f"failed={100 * (v('http_req_failed', 'rate') or 0):.2f}%")
print(f"latency ms: p50={v(d, 'med'):.0f} p95={v(d, 'p(95)'):.0f} p99={v(d, 'p(99)'):.0f} max={v(d, 'max'):.0f}")
PY
echo "--- $STATUS: $STARTED -> $FINISHED, files in $OUT"
[ "$STATUS" = Complete ]
