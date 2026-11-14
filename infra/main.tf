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
    tier   = var.workers[count.index].tier
    cpus   = var.workers[count.index].cpus
    memory = var.workers[count.index].memory
  }

  provisioner "local-exec" {
    command = <<-EOT
      docker update --cpus ${var.workers[count.index].cpus} \
        --memory ${var.workers[count.index].memory} \
        --memory-swap ${var.workers[count.index].memory} \
        k3d-${var.cluster_name}-agent-${count.index}
      kubectl --kubeconfig ${local.kubeconfig} label node \
        k3d-${var.cluster_name}-agent-${count.index} \
        continuum/tier=${var.workers[count.index].tier} continuum/type=sim --overwrite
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
  # tier -> k3d node container name (workers[i] is agent-i)
  tier_node = { for i, w in var.workers : w.tier => "k3d-${var.cluster_name}-agent-${i}" }

  # node container -> list of "peer:delay_ms:jitter_ms:loss_pct" specs
  netem_specs = {
    for tier, node in local.tier_node : node => [
      for l in var.links :
      "${local.tier_node[l.a == tier ? l.b : l.a]}:${l.rtt_ms / 2}:${l.jitter_ms}:${l.loss_pct}"
      if l.a == tier || l.b == tier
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

# Per-node OpenTelemetry agent: one DaemonSet per tier, so every metric carries
# the continuum.tier attribute. Re-applied whenever the cluster, the base manifest
# or the workers list changes.
resource "local_file" "otel_agent_ds" {
  for_each = { for w in var.workers : w.tier => w }
  filename = "${local.generated}/otel-agent-${each.key}.yaml"
  content  = templatefile("${path.module}/../k8s/base/otel-agent-daemonset.yaml.tftpl", { tier = each.key })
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
      # Remove the old single DaemonSet (pre-tier version) to avoid duplicate metrics
      kubectl --kubeconfig ${local.kubeconfig} -n observability delete ds otel-agent --ignore-not-found
      kubectl --kubeconfig ${local.kubeconfig} apply ${join(" ", [for f in local_file.otel_agent_ds : "-f ${abspath(f.filename)}"])}
      for t in ${join(" ", [for w in var.workers : w.tier])}; do
        kubectl --kubeconfig ${local.kubeconfig} -n observability rollout status ds/otel-agent-$t --timeout=180s
      done
    EOT
  }
}
