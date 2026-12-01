#!/usr/bin/env bash
# Run the onco-pipeline scanner (the load) as a Job on edge-1 (SITE=b: edge-3).
#   SITE     unset: namespace apps (v0.5); a|b: hospital site, namespace hosp-<SITE>
#   PROFILE  loadgen/profiles/<name>.json (default onoff-long), read as studies per minute
#   SEED     seed of the schedule and of the studies (default 1)
#   RUN      optional run id: saves the schedule and the scanner log in results/<RUN>/
#   RATE_SCALE  studies per minute per profile unit (default 1)
set -euo pipefail
cd "$(dirname "$0")/.."
export KUBECONFIG=$PWD/infra/.generated/kubeconfig-continuum.yaml
PROFILE=${PROFILE:-onoff-long} SEED=${SEED:-1} RUN=${RUN:-} RATE_SCALE=${RATE_SCALE:-1} SITE=${SITE:-}
# Site: namespace, scanner node and extra labels (none when SITE is unset).
case "$SITE" in
  "") NS=apps EDGE=edge-1 LABELS="" JOB_META="" ;;
  a) NS=hosp-a EDGE=edge-1 LABELS=", site: a" JOB_META=", labels: { site: a }" ;;
  b) NS=hosp-b EDGE=edge-3 LABELS=", site: b" JOB_META=", labels: { site: b }" ;;
  *) echo "ABORTED: SITE must be a, b or unset" >&2; exit 1 ;;
esac
SCHEDULE=$(./scripts/loadgen-schedule.py --profile "$PROFILE" --seed "$SEED")
[ -n "$SCHEDULE" ] || { echo "ABORTED: empty schedule" >&2; exit 1; }
kubectl -n "$NS" delete job onco-scanner --ignore-not-found --cascade=foreground --wait=true >/dev/null
kubectl -n "$NS" create configmap onco-scanner --from-literal=schedule.json="$SCHEDULE" \
  --dry-run=client -o yaml | kubectl apply -f - >/dev/null
[ -z "$SITE" ] || kubectl -n "$NS" label configmap onco-scanner site="$SITE" --overwrite >/dev/null
kubectl apply -f - >/dev/null <<YAML
apiVersion: batch/v1
kind: Job
metadata: { name: onco-scanner, namespace: $NS$JOB_META }
spec:
  backoffLimit: 0
  template:
    metadata: { labels: { app: onco-scanner$LABELS } }
    spec:
      restartPolicy: Never
      nodeSelector: { continuum/name: $EDGE }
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
echo "scanner started:${SITE:+ site=$SITE} profile=$PROFILE seed=$SEED ($(date +%H:%M:%S))"
kubectl -n "$NS" wait --for=condition=complete job/onco-scanner --timeout=3600s >/dev/null
LOG=$(kubectl -n "$NS" logs job/onco-scanner)
echo "$LOG" | tail -1
if [ -n "$RUN" ]; then
  mkdir -p "results/$RUN"
  printf '%s\n' "$SCHEDULE" > "results/$RUN/load-schedule.json"
  printf '%s\n' "$LOG" > "results/$RUN/scanner.log"
fi
