#!/bin/bash
# MACON per-link network emulation on a continuum node (tc netem), as
# scripts/netem-apply.sh does in the emulator: traffic to each peer node gets its
# own netem (delay = rtt/2 on each end, jitter, loss, optional rate); all other
# traffic (management VM, internet) is untouched.
#
# Usage: macon-netem apply | clear     (specs in /etc/macon/netem.specs:
#        "<peer ip>:<delay ms>:<jitter ms>:<loss %>:<rate mbit>" separated by spaces)
set -euo pipefail

SPECS_FILE="${MACON_NETEM_SPECS:-/etc/macon/netem.specs}"
read -r -a specs < "${SPECS_FILE}" || true
[ "${#specs[@]}" -gt 0 ] || { echo "macon-netem: no peers in ${SPECS_FILE}"; exit 0; }

# The interface that reaches the peers (ens5 on Nitro instances)
dev="$(ip -o route get "${specs[0]%%:*}" | sed -n 's/.* dev \([^ ]*\).*/\1/p')"
[ -n "${dev}" ] || { echo "macon-netem: no route to ${specs[0]%%:*}" >&2; exit 1; }

case "${1:-apply}" in
  clear)
    tc qdisc del dev "${dev}" root 2>/dev/null || true
    exit 0 ;;
  apply) ;;
  *) echo "usage: $0 apply|clear" >&2; exit 2 ;;
esac

modprobe sch_netem 2>/dev/null || true

# One band per peer + a last band for everything else (no impairment); at most 16
bands=$(( ${#specs[@]} + 1 ))
prio_map=""
for _ in $(seq 1 16); do prio_map+="$(( bands - 1 )) "; done

tc qdisc del dev "${dev}" root 2>/dev/null || true
# shellcheck disable=SC2086
tc qdisc add dev "${dev}" root handle 1: prio bands "${bands}" priomap ${prio_map}

i=0
for spec in "${specs[@]}"; do
  i=$(( i + 1 ))
  IFS=: read -r ip delay jitter loss rate <<< "${spec}"
  rate_args=()
  if [ -n "${rate:-}" ] && [ "${rate}" != 0 ]; then rate_args=(rate "${rate}mbit" limit 10000); fi
  tc qdisc add dev "${dev}" parent "1:${i}" handle "$(( i * 10 )):" \
    netem delay "${delay}ms" "${jitter}ms" loss "${loss}%" "${rate_args[@]}"
  tc filter add dev "${dev}" protocol ip parent 1: prio 1 u32 match ip dst "${ip}/32" flowid "1:${i}"
done

tc qdisc show dev "${dev}"
