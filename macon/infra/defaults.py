"""Design defaults of the emulated continuum (formerly the defaults of infra/variables.tf).

The single source of truth for the tier and link profiles: macon/topology.py,
macon/scenario.py and the k3d backend read them from here. Values are design
assumptions, not measurements. scripts/verify.sh keeps its own copy of the
design RTTs (DESIGN_LINKS_JSON overrides it).
"""
import copy

CLUSTER_NAME = "continuum"
DOCKER_NETWORK = "macon_default"
K3D_COLLECTOR = "host.k3d.internal:4317"     # how a k3d pod reaches the management-plane collector
PROMETHEUS_URL = "http://localhost:9090"

# Safety limit of `make cluster-up` (the scenario default is 13000, macon/scenario.py)
RAM_BUDGET_MB = 9000

# Hardware profile of every node of a tier: CPU quota and memory ceiling (Docker cgroups)
TIER_PROFILES = {
    "edge": {"profile": "rpi", "cpus": 1, "memory_mb": 1024},
    "fog": {"profile": "gateway", "cpus": 2, "memory_mb": 2048},
    "cloud": {"profile": "vm", "cpus": 4, "memory_mb": 4096},
}

# Network profile between two nodes, by relation. rtt_ms is split in half between
# the two ends (egress delay on each side); rate_mbit limits each direction (0 = none).
LINK_PROFILES = {
    "edge-fog-same": {"rtt_ms": 10, "jitter_ms": 1, "loss_pct": 0.5, "rate_mbit": 100},
    "edge-fog-other": {"rtt_ms": 30, "jitter_ms": 3, "loss_pct": 0.6, "rate_mbit": 50},
    "edge-edge-same": {"rtt_ms": 20, "jitter_ms": 2, "loss_pct": 0.5, "rate_mbit": 100},
    "edge-edge-other": {"rtt_ms": 40, "jitter_ms": 4, "loss_pct": 0.7, "rate_mbit": 50},
    "fog-fog": {"rtt_ms": 20, "jitter_ms": 2, "loss_pct": 0.1, "rate_mbit": 100},
    "cloud-fog": {"rtt_ms": 40, "jitter_ms": 2, "loss_pct": 0.05, "rate_mbit": 50},
    "cloud-edge": {"rtt_ms": 50, "jitter_ms": 5, "loss_pct": 0.5, "rate_mbit": 20},
    "cloud-cloud": {"rtt_ms": 2, "jitter_ms": 0.2, "loss_pct": 0, "rate_mbit": 1000},
}

# Helper image that runs tc inside a node's network namespace (same digest as scripts/netem-apply.sh)
NETEM_IMAGE = "nicolaka/netshoot@sha256:b09d9b21381f47a79b3cbcb30da25266dc17186ea00ae65e99fdc51396f48e70"

MIN_WORKERS, MAX_WORKERS = 2, 16        # tc prio supports at most 16 bands, one per peer


def tier_profiles():
    return copy.deepcopy(TIER_PROFILES)


def link_profiles():
    return copy.deepcopy(LINK_PROFILES)
