#!/usr/bin/env bash
# Check that the testbed is ready and works end to end (see macon/selftest.py).
#
#   scripts/selftest.sh            # every check + one smoke run (about 15 min)
#   scripts/selftest.sh --quick    # checks only (about 1 min)
#   scripts/selftest.sh --clean    # also remove leftovers of earlier runs (asks first)
#
# Exit code 0 = the testbed works; 1 = something FAILed (each FAIL line says what to run).
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 -m macon selftest "$@"
