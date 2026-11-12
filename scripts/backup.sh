#!/usr/bin/env bash
# Copia los volúmenes críticos a ./backups/<fecha>/ (tar.gz).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=backups/$(date +%Y%m%d-%H%M%S); mkdir -p "$OUT"
for v in ejabberd-db prometheus-data grafana-data agent-data; do
  docker run --rm -v macon_$v:/src:ro -v "$PWD/$OUT":/out alpine tar czf /out/$v.tar.gz -C /src .
done
echo "Backup en $OUT"
