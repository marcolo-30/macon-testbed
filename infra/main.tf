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
    agents: ${length(var.workers)}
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
  count      = length(var.workers)
  depends_on = [null_resource.cluster]

  triggers = {
    name    = var.workers[count.index].name
    tier    = var.workers[count.index].tier
    profile = var.workers[count.index].profile
    cpus    = var.workers[count.index].cpus
    memory  = var.workers[count.index].memory
  }

  provisioner "local-exec" {
    command = <<-EOT
      docker update --cpus ${var.workers[count.index].cpus} \
        --memory ${var.workers[count.index].memory} \
        --memory-swap ${var.workers[count.index].memory} \
        k3d-${var.cluster_name}-agent-${count.index}
      kubectl --kubeconfig ${local.kubeconfig} label node \
        k3d-${var.cluster_name}-agent-${count.index} \
        continuum/name=${var.workers[count.index].name} continuum/tier=${var.workers[count.index].tier} continuum/profile=${var.workers[count.index].profile} continuum/type=sim --overwrite
    EOT
  }
}

# Keep workloads off the control plane
resource "null_resource" "server_taint" {
  depends_on = [null_resource.cluster]

  provisioner "local-exec" {
    command = "kubectl --kubeconfig ${local.kubeconfig} taint node k3d-${var.cluster_name}-server-0 node-role.kubernetes.io/control-plane=true:NoSchedule --overwrite"
  }
}

# Pin k3s system pods (CoreDNS, metrics-server, local-path-provisioner)
# to the control plane so the edge/fog/cloud workers stay clean for experiments
resource "null_resource" "system_pods" {
  depends_on = [null_resource.cluster, null_resource.server_taint]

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
  node_container = { for i, w in var.workers : w.name => "k3d-${var.cluster_name}-agent-${i}" }

  # node container -> list of "peer:delay_ms:jitter_ms:loss_pct" specs
  netem_specs = {
    for name, node in local.node_container : node => [
      for l in var.links :
      "${local.node_container[l.a == name ? l.b : l.a]}:${l.rtt_ms / 2}:${l.jitter_ms}:${l.loss_pct}"
      if l.a == name || l.b == name
    ]
  }
}

# Per-destination network impairments (tc netem) between continuum tiers.
# Re-runs whenever the cluster is recreated or the link profile changes.
resource "null_resource" "netem" {
  count      = length(var.workers)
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
  for_each = { for w in var.workers : w.name => w }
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
      for n in ${join(" ", [for w in var.workers : w.name])}; do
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
