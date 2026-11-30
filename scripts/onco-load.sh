#!/usr/bin/env bash
# Run the onco-pipeline scanner (the load) as a Job on edge-1.
#   PROFILE  loadgen/profiles/<name>.json (default onoff-long), read as studies per minute
#   SEED     seed of the schedule and of the studies (default 1)
#   RUN      optional run id: saves the schedule and the scanner log in results/<RUN>/
#   RATE_SCALE  studies per minute per profile unit (default 1)
set -euo pipefail
cd "$(dirname "$0")/.."
export KUBECONFIG=$PWD/infra/.generated/kubeconfig-continuum.yaml
PROFILE=${PROFILE:-onoff-long} SEED=${SEED:-1} RUN=${RUN:-} RATE_SCALE=${RATE_SCALE:-1}
SCHEDULE=$(./scripts/loadgen-schedule.py --profile "$PROFILE" --seed "$SEED")
[ -n "$SCHEDULE" ] || { echo "ABORTED: empty schedule" >&2; exit 1; }
kubectl -n apps delete job onco-scanner --ignore-not-found --cascade=foreground --wait=true >/dev/null
kubectl -n apps create configmap onco-scanner --from-literal=schedule.json="$SCHEDULE" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl apply -f - >/dev/null <<YAML
apiVersion: batch/v1
kind: Job
metadata: { name: onco-scanner, namespace: apps }
spec:
  backoffLimit: 0
  template:
    metadata: { labels: { app: onco-scanner } }
    spec:
      restartPolicy: Never
      nodeSelector: { continuum/name: edge-1 }
      containers:
        - name: onco
          image: onco-pipeline:dev
          imagePullPolicy: Never
          env:
            - { name: ROLE, value: scanner }
            - { name: SEED, value: "$SEED" }
            - { name: RATE_SCALE, value: "$RATE_SCALE" }
            - name: K8S_NODE_NAME
              valueFrom: { fieldRef: { fieldPath: spec.nodeName } }
          volumeMounts: [{ name: schedule, mountPath: /config }]
      volumes: [{ name: schedule, configMap: { name: onco-scanner } }]
YAML
echo "scanner started: profile=$PROFILE seed=$SEED ($(date +%H:%M:%S))"
kubectl -n apps wait --for=condition=complete job/onco-scanner --timeout=3600s >/dev/null
LOG=$(kubectl -n apps logs job/onco-scanner)
echo "$LOG" | tail -1
if [ -n "$RUN" ]; then
  mkdir -p "results/$RUN"
  printf '%s\n' "$SCHEDULE" > "results/$RUN/load-schedule.json"
  printf '%s\n' "$LOG" > "results/$RUN/scanner.log"
fi
