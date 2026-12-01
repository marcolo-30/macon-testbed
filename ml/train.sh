#!/usr/bin/env bash
# Train and evaluate the breach predictor in the pinned image (no local Python deps).
#   ml/train.sh [DATA_CSV] [extra train_tree.py args]
#   ml/train.sh --simulate DATA_CSV [simulate_policy.py args]   (what the policies would have done)
#   ml/train.sh --placement DATA_CSV [simulate_placement.py args] (cost-based return home, calibration)
# The model goes to ml/models/tree-<dataset>.pkl and .json unless --model is given.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE="python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b"
SCRIPT=train
if [ "${1:-}" = "--simulate" ]; then SCRIPT=simulate; shift; fi
if [ "${1:-}" = "--placement" ]; then SCRIPT=placement; shift; fi
DATA="${1:?usage: ml/train.sh [--simulate] DATA_CSV [args]}"
shift || true
[ -f "$DATA" ] || { echo "ABORTED: no dataset $DATA (run ml/build_dataset.py first)"; exit 1; }
DATA_DIR="$(cd "$(dirname "$DATA")" && pwd)"
NAME="$(basename "$DATA" .csv)"
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD:/repo" -v "$DATA_DIR:/data:ro" -w /repo "$IMAGE" sh -c "
    pip install -q --disable-pip-version-check --no-cache-dir --target /tmp/py -r ml/requirements.txt &&
    if [ $SCRIPT = simulate ]; then
      PYTHONPATH=/tmp/py python ml/simulate_policy.py --data /data/$NAME.csv $*
    elif [ $SCRIPT = placement ]; then
      PYTHONPATH=/tmp/py python ml/simulate_placement.py --data /data/$NAME.csv $*
    else
      PYTHONPATH=/tmp/py python ml/train_tree.py --data /data/$NAME.csv \
        --model ml/models/tree-$NAME.json $*
    fi"
