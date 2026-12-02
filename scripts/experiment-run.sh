#!/usr/bin/env bash
# One experiment = one or more runs, each: prepare -> load -> collect -> summary -> plot.
#   RUN      base name (required). Run ids: <RUN>-s<seed>-r<k>
#   POLICY   policy in agent/policies/ or "passive" (default)
#   PARAMS   JSON object with the policy params (default {})
#   PROFILE  load profile in loadgen/profiles/ (default ramp)
#   SEEDS    space-separated seeds (default "1"); same seeds across policies = paired runs
#   REPEAT   runs per seed (default 1): same load again, measures run-to-run noise
#   APP_NODE start node (default edge-1);  POST_S recovery time after the load (default 60)
#   ALLOW_DIRTY=1  run with uncommitted changes (the manifest records them)
#   ALIGN_MIN  start each load at the next multiple of N minutes of the clock (default 0 = now),
#              so runs fall on round times in Grafana (use a slot longer than one run)
# Example: make experiment RUN=cmp POLICY=legacy/threshold PARAMS='{"p95_ms_max": 300}' PROFILE=onoff SEEDS="1 2 3"
set -euo pipefail
cd "$(dirname "$0")/.."

RUN=${RUN:-}
SEEDS=${SEEDS:-${SEED:-1}}
REPEAT=${REPEAT:-1}
ALIGN_MIN=${ALIGN_MIN:-0}
export POLICY=${POLICY:-passive} PARAMS=${PARAMS:-"{}"} PROFILE=${PROFILE:-ramp}
export APP_NODE=${APP_NODE:-edge-1} POST_S=${POST_S:-60}

fail() { echo "ABORTED: $*" >&2; exit 1; }

[[ $RUN =~ ^[A-Za-z0-9._-]+$ ]] || fail "RUN must be set and use only letters, digits, . _ -"
[[ $REPEAT =~ ^[1-9][0-9]*$ ]] || fail "REPEAT must be a positive integer"
[[ $ALIGN_MIN =~ ^[0-9]+$ ]] || fail "ALIGN_MIN must be a number of minutes"
for s in $SEEDS; do [[ $s =~ ^[0-9]+$ ]] || fail "SEEDS must be integers (got '$s')"; done
[ -f "loadgen/profiles/$PROFILE.json" ] || fail "loadgen/profiles/$PROFILE.json not found (make load-profiles)"
if [ -n "$(git status --porcelain)" ] && [ "${ALLOW_DIRTY:-0}" != 1 ]; then
  git status --short >&2
  fail "uncommitted changes: commit them, or ALLOW_DIRTY=1 for a test run"
fi

runs=()
for seed in $SEEDS; do
  for k in $(seq 1 "$REPEAT"); do
    id="$RUN-s$seed-r$k"
    [ ! -e "results/$id" ] || fail "results/$id already exists: choose another RUN"
    runs+=("$id:$seed")
  done
done
dur=$(./scripts/loadgen-schedule.py --profile "$PROFILE" --seed "${SEEDS%% *}" |
      python3 -c 'import json,sys; print(json.load(sys.stdin)["duration_s"])')
echo "=== experiment $RUN: policy=$POLICY profile=$PROFILE seeds=[$SEEDS] repeat=$REPEAT -> ${#runs[@]} runs"
echo "    about $(( ${#runs[@]} * (dur + POST_S + 60) / 60 )) min"

i=0
for entry in "${runs[@]}"; do
  id=${entry%%:*}; seed=${entry##*:}; i=$((i + 1))
  echo
  echo "=== [$i/${#runs[@]}] $id (seed $seed)"
  RUN=$id ./scripts/experiment-prepare.sh | grep -E 'READY|manifest.json'
  if [ "$ALIGN_MIN" -gt 0 ]; then
    slot=$((ALIGN_MIN * 60)); now=$(date +%s); start=$(( (now / slot + 1) * slot ))
    echo "    waiting until $(date -d @$start +%H:%M) to start the load"
    sleep $((start - now))
  fi
  RUN=$id SEED=$seed ./scripts/load-run.sh | tail -3
  RUN=$id ./scripts/experiment-collect.py | tail -1
  RUN=$id ./scripts/experiment-summary.py | tail -n +3
  make --no-print-directory plot RUN="$id" | tail -1
done

echo
./scripts/experiments-table.py
