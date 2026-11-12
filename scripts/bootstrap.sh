#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] && set -a && . ./.env && set +a
D=${XMPP_DOMAIN:-macon.local}
reg() { docker compose exec -T ejabberd ejabberdctl register "$1" "$D" "$2" 2>&1 | grep -v "already registered" || true; }
echo "Esperando a ejabberd..."
until docker compose exec -T ejabberd ejabberdctl status >/dev/null 2>&1; do sleep 2; done
reg "${XMPP_ADMIN_USER:-admin}" "${XMPP_ADMIN_PASS:-change-me}"
for pair in ${XMPP_AGENTS:-}; do reg "${pair%%:*}" "${pair#*:}"; done
echo "OK: cuentas XMPP listas en $D"
