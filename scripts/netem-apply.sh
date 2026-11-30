#!/usr/bin/env bash
# Apply per-destination network impairments (netem) on a k3d node container.
#
# Usage:
#   DOCKER_NETWORK=<network> netem-apply.sh <node> <peer>:<delay_ms>:<jitter_ms>:<loss_pct>[:<rate_mbit>] ...
#
# Traffic to each listed peer gets its own netem; all other traffic is untouched.
# rate_mbit > 0 limits the egress bandwidth to that peer (both ends do it, so the
# link is limited in each direction); 0 or absent = no limit.
# Rules are lost if the node container restarts.
set -euo pipefail

NODE="${1:?node container name required}"; shift
NETWORK="${DOCKER_NETWORK:-macon_default}"
IMAGE="${NETEM_IMAGE:-nicolaka/netshoot@sha256:b09d9b21381f47a79b3cbcb30da25266dc17186ea00ae65e99fdc51396f48e70}"   # pin a version before publishing

# Run tc inside the node's network namespace through a helper container
tcx() { docker run --rm --network "container:${NODE}" --cap-add NET_ADMIN "${IMAGE}" tc "$@"; }
peer_ip() { docker inspect -f "{{(index .NetworkSettings.Networks \"${NETWORK}\").IPAddress}}" "$1"; }

# One band per peer + a last band for everything else (no impairment)
bands=$(( $# + 1 ))
prio_map=""
for _ in $(seq 1 16); do prio_map+="$(( bands - 1 )) "; done

# Start clean (also removes the manual 50 ms rule from the earlier test)
tcx qdisc del dev eth0 root 2>/dev/null || true
tcx qdisc add dev eth0 root handle 1: prio bands "${bands}" priomap ${prio_map}

i=0
for spec in "$@"; do
  i=$(( i + 1 ))
  IFS=: read -r peer delay jitter loss rate <<< "${spec}"
  ip="$(peer_ip "${peer}")"
  # With a rate, netem queues the excess: a longer queue (packets) so a burst
  # (a study, a state checkpoint) is delayed rather than tail-dropped.
  rate_args=()
  if [ -n "${rate:-}" ] && [ "${rate}" != 0 ]; then rate_args=(rate "${rate}mbit" limit 10000); fi
  tcx qdisc add dev eth0 parent "1:${i}" handle "$(( i * 10 )):" \
    netem delay "${delay}ms" "${jitter}ms" loss "${loss}%" "${rate_args[@]}"
  tcx filter add dev eth0 protocol ip parent 1: prio 1 u32 match ip dst "${ip}/32" flowid "1:${i}"
done

tcx qdisc show dev eth0
