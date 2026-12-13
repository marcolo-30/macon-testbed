locals {
  ssh_mgmt  = "ssh -A ubuntu@${aws_eip.mgmt.public_ip}"
  k3s_yaml  = "sudo cat /etc/rancher/k3s/k3s.yaml"
  vcpus     = { for t in ["edge", "fog", "cloud"] : t => data.aws_ec2_instance_type.this[var.tier_instance_types[t]].default_vcpus }
  memory_mb = { for t in ["edge", "fog", "cloud"] : t => data.aws_ec2_instance_type.this[var.tier_instance_types[t]].memory_size }
}

output "management_public_ip" {
  description = "Public IP of the management VM (SSH, Grafana, Prometheus from admin_cidr)."
  value       = aws_eip.mgmt.public_ip
}

output "management_private_ip" {
  description = "Private IP of the management VM (what the cluster pods use)."
  value       = local.mgmt_ip
}

output "grafana_url" {
  description = "Grafana (user admin, password = grafana_admin_password)."
  value       = "http://${aws_eip.mgmt.public_ip}:3000"
}

output "prometheus_public_url" {
  description = "Prometheus from admin_cidr (no auth: keep admin_cidr narrow)."
  value       = "http://${aws_eip.mgmt.public_ip}:9090"
}

output "ssh_management" {
  description = "SSH to the management VM with agent forwarding (it is also the jump host to the nodes)."
  value       = local.ssh_mgmt
}

output "wait_ready_command" {
  description = "Run on your computer: waits until the management VM finished its setup (cloud-init) and lists the nodes."
  value       = "${local.ssh_mgmt} 'cloud-init status --wait && tail -n 3 /var/log/macon-init.log'"
}

output "kubeconfig_command_on_management" {
  description = "Run ON the management VM (after ssh_management): writes ~/.kube/macon-aws.yaml pointing to the control plane's private IP. Recommended: run macon there."
  value       = "mkdir -p ~/.kube && ssh -o StrictHostKeyChecking=accept-new ubuntu@${local.server_ip} '${local.k3s_yaml}' | sed 's#https://127.0.0.1:6443#https://${local.server_ip}:6443#' > ~/.kube/macon-aws.yaml && chmod 600 ~/.kube/macon-aws.yaml"
}

output "kubeconfig_command" {
  description = "Run on your computer: writes ~/.kube/macon-aws.yaml pointing to the control plane's public IP (reachable from admin_cidr only)."
  value       = "mkdir -p ~/.kube && ssh -o StrictHostKeyChecking=accept-new -J ubuntu@${aws_eip.mgmt.public_ip} ubuntu@${local.server_ip} '${local.k3s_yaml}' | sed 's#https://127.0.0.1:6443#https://${aws_eip.server.public_ip}:6443#' > ~/.kube/macon-aws.yaml && chmod 600 ~/.kube/macon-aws.yaml"
}

output "registry" {
  description = "Image registry on the management VM, as the nodes see it (plain HTTP inside the VPC). Images for the cluster: <registry>/<name>:<tag>, built for linux/arm64 with the default instance types."
  value       = local.registry
}

output "nodes" {
  description = "Logical node -> private IP, instance type, tier, parent (the Kubernetes node name is the logical name)."
  value = {
    for n in local.nodes : n.name => {
      private_ip    = local.node_ip[n.name]
      instance_type = var.tier_instance_types[n.tier]
      tier          = n.tier
      parent        = n.parent
    }
  }
}

output "links" {
  description = "Design link profile of every pair of nodes (applied with netem when emulate_latency is true)."
  value       = [for l in local.links : "${l.a} <-> ${l.b}: ${l.relation}, ${l.rtt_ms} ms${l.rate_mbit > 0 ? ", ${l.rate_mbit} Mbit/s" : ""}"]
}

output "infra_block" {
  description = "Paste into a scenario file (macon run on the management VM, where these addresses answer)."
  value       = <<-EOT
    infra:
      backend: existing
      kubeconfig: ~/.kube/macon-aws.yaml
      collector: ${local.mgmt_ip}:4317
      prometheus_url: http://${local.mgmt_ip}:9090
      label_nodes: false          # the nodes were labelled continuum/* at join
      emulate_latency: false      # ${var.emulate_latency ? "netem already applied by the nodes at boot (emulate_latency = true here)" : "no netem on the nodes (emulate_latency = false here); true would add it from the scenario"}
  EOT
}

output "scenario_topology" {
  description = "A topology block that matches these instances (counts, profile labels, real vCPUs and memory), to paste into the scenario."
  value       = <<-EOT
    topology:
      fogs:
    %{for i in range(var.fog_count)~}
        fog-${i + 1}: {edges: ${var.edges_per_fog}}
    %{endfor~}
      clouds: ${var.cloud_count}
      ram_budget_mb: ${sum([for n in local.nodes : local.memory_mb[n.tier]])}
      tier_profiles:
    %{for t in ["edge", "fog", "cloud"]~}
        ${t}: {profile: ${var.tier_profiles[t]}, cpus: ${local.vcpus[t]}, memory_mb: ${local.memory_mb[t]}}
    %{endfor~}
  EOT
}
