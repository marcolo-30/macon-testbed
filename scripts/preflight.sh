#!/usr/bin/env bash
# Verifies that the required tools are available before running the testbed.
ok=1
check() {
  if command -v "$1" >/dev/null 2>&1; then
    printf '  [ok]      %s\n' "$1"
  else
    printf '  [missing] %s  -> %s\n' "$1" "$2"; ok=0
  fi
}
echo "Checking prerequisites..."
check docker  "install Docker; on WSL enable Docker Desktop WSL integration (see README)"
check k3d     "see README, section 1"
check kubectl "see README, section 1"
check make    "sudo apt install make"
check curl    "sudo apt install curl"
check python3 "sudo apt install python3"
if command -v docker >/dev/null 2>&1; then
  docker info >/dev/null 2>&1 && echo "  [ok]      docker daemon reachable" \
    || { echo "  [error]   docker daemon not reachable (is Docker running?)"; ok=0; }
  docker compose version >/dev/null 2>&1 && echo "  [ok]      docker compose v2" \
    || { echo "  [missing] docker compose v2 plugin"; ok=0; }
fi
if command -v python3 >/dev/null 2>&1; then
  python3 -c 'import yaml' 2>/dev/null && echo "  [ok]      python3 PyYAML" \
    || { echo "  [missing] PyYAML  -> pip install -r macon/requirements.txt"; ok=0; }
fi
if [ "$ok" -eq 1 ]; then echo "All good."; else echo "Fix the items above and re-run: make preflight"; exit 1; fi
