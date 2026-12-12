#!/usr/bin/env bash
# Re-apply the per-link latency rules (tc netem), lost when Docker or the host restarts.
# Plans first and applies only if the plan touches nothing but null_resource.netem[*],
# so a topology that differs from the cluster's (TF_VAR_*) can never recreate it.
# Usage: make netem-reapply   (DRY_RUN=1: plan and check only)
set -euo pipefail
cd "$(dirname "$0")/../infra"
R=$(terraform state list | grep '^null_resource.netem' | sed 's/^/-replace=/' || true)
[ -n "$R" ] || { echo "no netem resources in the Terraform state (make cluster-up first)"; exit 1; }
PLAN=$(mktemp)
trap 'rm -f "$PLAN"' EXIT
# shellcheck disable=SC2086
terraform plan -input=false -no-color -out="$PLAN" -target=null_resource.netem $R >/dev/null
OTHER=$(terraform show -no-color "$PLAN" | grep -E '^  # ' | grep -v '^  # null_resource\.netem\[[0-9]*\] will be replaced' || true)
if [ -n "$OTHER" ]; then
  echo "ABORTED: the plan would change more than netem (is the topology the cluster's? same FOG/EDGE_PER_FOG/CLOUD as cluster-up):"
  echo "$OTHER"
  exit 1
fi
echo "plan: only netem rules ($(echo "$R" | wc -w) nodes)"
[ "${DRY_RUN:-0}" = 1 ] && exit 0
terraform apply -input=false -no-color "$PLAN" | tail -1
