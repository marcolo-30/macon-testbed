locals {
  generated  = "${path.module}/.generated"
  config     = "${local.generated}/k3d-${var.cluster_name}.yaml"
  kubeconfig = "${local.generated}/kubeconfig-${var.cluster_name}.yaml"
}

# k3d cluster definition: 1 control plane + N workers on the shared Docker network
resource "local_file" "k3d_config" {
  filename = local.config
  content  = <<-EOT
    apiVersion: k3d.io/v1alpha5
    kind: Simple
    metadata:
      name: ${var.cluster_name}
    servers: 1
    agents: ${length(local.workers)}
    network: ${var.docker_network}
    options:
      k3s:
        extraArgs:
          - arg: --disable=traefik
            nodeFilters: ["server:*"]
  EOT
}

# Create / destroy the cluster through the k3d CLI
resource "null_resource" "cluster" {
  lifecycle {
    precondition {
      condition     = length(local.workers) >= 2 && length(local.workers) <= 16
      error_message = "The cluster needs between 2 and 16 workers (tc prio supports at most 16 bands, one per peer)."
    }
    precondition {
      condition     = local.total_memory_mb <= var.ram_budget_mb
      error_message = "Worker memory ceilings add up to ${local.total_memory_mb} MB, above ram_budget_mb (${var.ram_budget_mb} MB). Lower the node counts or raise the budget (make cluster-up RAM_BUDGET_MB=...)."
    }
  }

  triggers = {
    name   = var.cluster_name
    config = local_file.k3d_config.content_sha256
  }

  provisioner "local-exec" {
    command = "k3d cluster create --config ${local.config} && k3d kubeconfig get ${var.cluster_name} > ${local.kubeconfig}"
  }

  provisioner "local-exec" {
    when    = destroy
    command = "k3d cluster delete ${self.triggers.name}"
  }
}

output "kubeconfig" {
  description = "Path to the generated kubeconfig."
  value       = local.kubeconfig
}

# Per-worker resource limits (Docker cgroups) and continuum labels
resource "null_resource" "worker" {
  count      = length(local.workers)
  depends_on = [null_resource.cluster]

  triggers = {
    cluster_id = null_resource.cluster.id
    name       = local.workers[count.index].name
    parent     = local.workers[count.index].parent
    tier       = local.workers[count.index].tier
    profile    = local.workers[count.index].profile
    cpus       = local.workers[count.index].cpus
    memory     = local.workers[count.index].memory
  }

  provisioner "local-exec" {
    command = <<-EOT
      docker update --cpus ${local.workers[count.index].cpus} \
        --memory ${local.workers[count.index].memory} \
        --memory-swap ${local.workers[count.index].memory} \
        k3d-${var.cluster_name}-agent-${count.index}
      kubectl --kubeconfig ${local.kubeconfig} label node \
        k3d-${var.cluster_name}-agent-${count.index} \
        continuum/name=${local.workers[count.index].name} continuum/tier=${local.workers[count.index].tier} continuum/profile=${local.workers[count.index].profile} ${local.workers[count.index].parent != "" ? "continuum/parent=${local.workers[count.index].parent}" : ""} continuum/type=sim --overwrite
    EOT
  }
}

# Keep workloads off the control plane
resource "null_resource" "server_taint" {
  depends_on = [null_resource.cluster]

  triggers = {
    cluster_id = null_resource.cluster.id
  }

  provisioner "local-exec" {
    command = "kubectl --kubeconfig ${local.kubeconfig} taint node k3d-${var.cluster_name}-server-0 node-role.kubernetes.io/control-plane=true:NoSchedule --overwrite"
  }
}

# Pin k3s system pods (CoreDNS, metrics-server, local-path-provisioner)
# to the control plane so the edge/fog/cloud workers stay clean for experiments
resource "null_resource" "system_pods" {
  depends_on = [null_resource.cluster, null_resource.server_taint]

  triggers = {
    cluster_id = null_resource.cluster.id
  }

  provisioner "local-exec" {
    command = <<-EOT
      for d in coredns local-path-provisioner metrics-server; do
        # Wait (up to ~2 min) for k3s to create the deployment
        for i in $(seq 1 60); do
          kubectl --kubeconfig ${local.kubeconfig} -n kube-system get deployment "$d" >/dev/null 2>&1 && break
          sleep 2
        done
        kubectl --kubeconfig ${local.kubeconfig} -n kube-system patch deployment "$d" --type merge -p '{
          "spec": {"template": {"spec": {
            "nodeSelector": {"node-role.kubernetes.io/control-plane": "true"},
            "tolerations": [{"key": "node-role.kubernetes.io/control-plane", "operator": "Exists", "effect": "NoSchedule"}]
          }}}}'
      done
    EOT
  }
}

locals {
  # logical node name -> k3d node container name (workers[i] is agent-i)
  node_container = { for i, w in local.workers : w.name => "k3d-${var.cluster_name}-agent-${i}" }

  # node container -> list of "peer:delay_ms:jitter_ms:loss_pct:rate_mbit" specs
  netem_specs = {
    for name, node in local.node_container : node => [
      for l in local.links :
      "${local.node_container[l.a == name ? l.b : l.a]}:${l.rtt_ms / 2}:${l.jitter_ms}:${l.loss_pct}:${l.rate_mbit}"
      if l.a == name || l.b == name
    ]
  }
}

# Per-destination network impairments (tc netem) between continuum tiers.
# Re-runs whenever the cluster is recreated or the link profile changes.
resource "null_resource" "netem" {
  count      = length(local.workers)
  depends_on = [null_resource.cluster, null_resource.worker]

  triggers = {
    cluster_id = null_resource.cluster.id
    specs      = join(" ", local.netem_specs["k3d-${var.cluster_name}-agent-${count.index}"])
  }

  provisioner "local-exec" {
    environment = {
      DOCKER_NETWORK = var.docker_network
    }
    command = "${abspath("${path.module}/../scripts/netem-apply.sh")} k3d-${var.cluster_name}-agent-${count.index} ${join(" ", local.netem_specs["k3d-${var.cluster_name}-agent-${count.index}"])}"
  }
}

# Per-node OpenTelemetry agent: one DaemonSet per logical node (pinned with the
# continuum/name label), so every metric carries continuum.node/tier/profile/type.
resource "local_file" "otel_agent_ds" {
  for_each = { for w in local.workers : w.name => w }
  filename = "${local.generated}/otel-agent-${each.key}.yaml"
  content = templatefile("${path.module}/../k8s/base/otel-agent-daemonset.yaml.tftpl", {
    name    = each.value.name
    tier    = each.value.tier
    profile = each.value.profile
  })
}

resource "null_resource" "otel_agent" {
  depends_on = [null_resource.cluster, null_resource.system_pods, null_resource.worker]

  triggers = {
    cluster_id = null_resource.cluster.id
    base       = filesha256("${path.module}/../k8s/base/otel-agent.yaml")
    daemonsets = join(",", [for f in local_file.otel_agent_ds : f.content_sha256])
  }

  provisioner "local-exec" {
    command = <<-EOT
      kubectl --kubeconfig ${local.kubeconfig} apply -f ${abspath("${path.module}/../k8s/base/otel-agent.yaml")}
      # Remove older DaemonSet layouts (single / per-tier) to avoid duplicate metrics
      kubectl --kubeconfig ${local.kubeconfig} -n observability delete ds otel-agent otel-agent-edge otel-agent-fog otel-agent-cloud --ignore-not-found
      kubectl --kubeconfig ${local.kubeconfig} apply ${join(" ", [for f in local_file.otel_agent_ds : "-f ${abspath(f.filename)}"])}
      for n in ${join(" ", [for w in local.workers : w.name])}; do
        kubectl --kubeconfig ${local.kubeconfig} -n observability rollout status ds/otel-agent-$n --timeout=180s
      done
    EOT
  }
}

# Network probe: TCP connect time between continuum nodes, exported through the
# node-local OTel agent. Part of the measurement layer, so it lives with the cluster.
resource "null_resource" "netprobe" {
  depends_on = [null_resource.otel_agent]

  triggers = {
    cluster_id = null_resource.cluster.id
    probe      = filesha256("${path.module}/../tools/netprobe/probe.py")
    dockerfile = filesha256("${path.module}/../tools/netprobe/Dockerfile")
    reqs       = filesha256("${path.module}/../tools/netprobe/requirements.txt")
    manifest   = filesha256("${path.module}/../k8s/base/netprobe.yaml")
  }

  provisioner "local-exec" {
    command = <<-EOT
      set -e
      docker build -t netprobe:dev ${abspath("${path.module}/../tools/netprobe")}
      k3d image import netprobe:dev -c ${var.cluster_name}
      kubectl --kubeconfig ${local.kubeconfig} apply -f ${abspath("${path.module}/../k8s/base/netprobe.yaml")}
      # The image tag does not change on rebuild, so force the pods to pick up the new image
      kubectl --kubeconfig ${local.kubeconfig} -n observability rollout restart ds/netprobe
      kubectl --kubeconfig ${local.kubeconfig} -n observability rollout status ds/netprobe --timeout=180s
    EOT
  }
}

# Nodes and links generated from the hierarchy: fog_count fog nodes, edges_per_fog edge
# nodes under each fog and cloud_count cloud nodes (unless explicit lists are given).
# Order matters: workers[i] becomes k3d agent-i, so edge nodes come first (edge-1 = agent-0).
locals {
  edge_nodes = [
    for i in range(var.fog_count * var.edges_per_fog) : {
      name    = "edge-${i + 1}"
      tier    = "edge"
      profile = var.tier_profiles["edge"].profile
      cpus    = var.tier_profiles["edge"].cpus
      memory  = "${var.tier_profiles["edge"].memory_mb}m"
      parent  = "fog-${floor(i / var.edges_per_fog) + 1}"
    }
  ]

  fog_nodes = [
    for i in range(var.fog_count) : {
      name    = "fog-${i + 1}"
      tier    = "fog"
      profile = var.tier_profiles["fog"].profile
      cpus    = var.tier_profiles["fog"].cpus
      memory  = "${var.tier_profiles["fog"].memory_mb}m"
      parent  = ""
    }
  ]

  cloud_nodes = [
    for i in range(var.cloud_count) : {
      name    = "cloud-${i + 1}"
      tier    = "cloud"
      profile = var.tier_profiles["cloud"].profile
      cpus    = var.tier_profiles["cloud"].cpus
      memory  = "${var.tier_profiles["cloud"].memory_mb}m"
      parent  = ""
    }
  ]

  generated_workers = concat(local.edge_nodes, local.fog_nodes, local.cloud_nodes)

  workers = var.workers != null ? var.workers : tolist(local.generated_workers)

  # Hierarchy group: the fog an edge hangs from, the fog itself, none for cloud
  group = {
    for w in local.workers :
    w.name => w.tier == "edge" ? w.parent : (w.tier == "fog" ? w.name : "")
  }

  # Every unordered pair of nodes gets the link profile of its relation
  pairs = flatten([
    for i, a in local.workers : [
      for j, b in local.workers : {
        a = a.name
        b = b.name
        key = (
          contains(["edge-edge", "edge-fog"], join("-", sort([a.tier, b.tier])))
          ? "${join("-", sort([a.tier, b.tier]))}-${local.group[a.name] == local.group[b.name] ? "same" : "other"}"
          : join("-", sort([a.tier, b.tier]))
        )
      } if i < j
    ]
  ])

  generated_links = [for p in local.pairs : merge({ a = p.a, b = p.b }, var.link_profiles[p.key])]

  links = var.links != null ? var.links : tolist(local.generated_links)

  total_memory_mb = sum([
    for w in local.workers :
    tonumber(regex("^[0-9]+", w.memory)) * (lower(substr(w.memory, length(w.memory) - 1, 1)) == "g" ? 1024 : 1)
  ])
}

output "topology" {
  description = "Generated nodes and links."
  value = {
    workers = [for w in local.workers : "${w.name} (${w.tier}${w.parent != "" ? ", parent ${w.parent}" : ""})"]
    links   = [for l in local.links : "${l.a} <-> ${l.b}: ${l.rtt_ms} ms${l.rate_mbit > 0 ? ", ${l.rate_mbit} Mbit/s" : ""}"]
  }
}
