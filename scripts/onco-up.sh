#!/usr/bin/env bash
# Build the onco-pipeline image, import it into k3d and (re)deploy the pipeline.
# Same pattern as qos-app: the tag does not change, so the pods are restarted.
set -euo pipefail
cd "$(dirname "$0")/.."
export KUBECONFIG=$PWD/infra/.generated/kubeconfig-continuum.yaml
docker build -q -t onco-pipeline:dev apps/onco-pipeline >/dev/null
k3d image import onco-pipeline:dev -c continuum >/dev/null
kubectl apply -f k8s/apps/onco-pipeline.yaml >/dev/null
kubectl -n apps rollout restart deploy -l part-of=onco >/dev/null
for d in onco-broker onco-archive onco-ingest onco-assembler onco-analysis onco-triage; do
  kubectl -n apps rollout status deploy/$d --timeout=180s >/dev/null
done
kubectl -n apps get pods -l part-of=onco -o custom-columns=POD:.metadata.name,NODE:.spec.nodeName,READY:.status.containerStatuses[0].ready --no-headers
echo "onco-pipeline deployed"
