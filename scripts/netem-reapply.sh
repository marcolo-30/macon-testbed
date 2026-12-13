#!/usr/bin/env bash
# Re-apply the per-link latency rules (tc netem), lost when Docker or the host restarts.
# Only nodes whose live tc rules are missing or differ are touched; it refuses when the
# cluster differs from the topology in anything else (node set, labels, limits).
# Usage: make netem-reapply   (DRY_RUN=1: report only). Topology: FOG, EDGE_PER_FOG, CLOUD
# (and RAM_BUDGET_MB) as for cluster-up; make exports them from local.mk.
set -euo pipefail
cd "$(dirname "$0")/.."
ARGS=(--fog "${FOG:-1}" --edge-per-fog "${EDGE_PER_FOG:-1}" --cloud "${CLOUD:-1}" --ram-budget-mb "${RAM_BUDGET_MB:-9000}")
[ "${DRY_RUN:-0}" = 1 ] && ARGS+=(--dry-run)
exec python3 -m macon infra netem "${ARGS[@]}"
