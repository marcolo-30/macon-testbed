#!/usr/bin/env bash
# Snapshot TSDB de Prometheus asociado a un experimento -> results/<RUN>/prometheus-snapshot
set -euo pipefail
cd "$(dirname "$0")/.."
RUN=${1:?uso: snapshot.sh <run-id>}
NAME=$(curl -s -XPOST localhost:9090/api/v1/admin/tsdb/snapshot | sed -E 's/.*"name":"([^"]+)".*/\1/')
mkdir -p results/$RUN
docker compose cp prometheus:/prometheus/snapshots/$NAME results/$RUN/prometheus-snapshot
git rev-parse HEAD > results/$RUN/git-sha.txt 2>/dev/null || true
echo "Snapshot en results/$RUN"
