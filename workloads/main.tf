# Applications deployed on top of the plane under test (separate state from infra/).
# Requires the cluster to exist: run `make cluster-up` first.

locals {
  kubeconfig = abspath("${path.module}/../infra/.generated/kubeconfig-${var.cluster_name}.yaml")
  app_dir    = abspath("${path.module}/../apps/qos-app")
  manifest   = abspath("${path.module}/../k8s/apps/qos-app.yaml")
  rbac       = abspath("${path.module}/../k8s/apps/macon-agent-rbac.yaml")
  # Kubeconfig of the MACON agent (ServiceAccount token), mounted by compose
  agent_kubeconfig = abspath("${path.module}/.generated/kubeconfig-macon-agent.yaml")
}

# Build the QoS app image and import it into the k3d cluster
resource "null_resource" "app_image" {
  triggers = {
    app        = filesha256("${path.module}/../apps/qos-app/app.py")
    dockerfile = filesha256("${path.module}/../apps/qos-app/Dockerfile")
    reqs       = filesha256("${path.module}/../apps/qos-app/requirements.txt")
    # The kubeconfig is regenerated every time the cluster is created, so a new
    # cluster (which has lost the imported image) re-triggers this resource
    kubeconfig = filesha256(local.kubeconfig)
  }

  provisioner "local-exec" {
    command = "docker build -t ${var.app_image} ${local.app_dir} && k3d image import ${var.app_image} -c ${var.cluster_name}"
  }
}

# Deploy the QoS app (namespace, deployment, service)
resource "null_resource" "app" {
  depends_on = [null_resource.app_image]

  triggers = {
    manifest_sha    = filesha256("${path.module}/../k8s/apps/qos-app.yaml")
    image           = null_resource.app_image.id
    manifest_path   = local.manifest
    kubeconfig_path = local.kubeconfig
  }

  provisioner "local-exec" {
    command = <<-EOT
      set -e
      kubectl --kubeconfig ${local.kubeconfig} apply -f ${local.manifest}
      # The image tag does not change on rebuild, so force pods to pick up the new image
      kubectl --kubeconfig ${local.kubeconfig} -n apps rollout restart deploy/qos-app
      kubectl --kubeconfig ${local.kubeconfig} -n apps rollout status deploy/qos-app --timeout=180s
    EOT
  }

  provisioner "local-exec" {
    when    = destroy
    command = "kubectl --kubeconfig ${self.triggers.kubeconfig_path} delete -f ${self.triggers.manifest_path} --ignore-not-found || true"
  }
}

# The k6 load is per-run data, not infrastructure: scripts/load-run.sh creates
# its ConfigMap (loadgen/load.js + the schedule for PROFILE/SEED) on every run.

# Least-privilege identity for the MACON agent + its kubeconfig (token of a
# ServiceAccount, server reachable from the macon_default network). The agent
# container mounts workloads/.generated/ and reloads the file when it changes.
resource "null_resource" "agent_rbac" {
  depends_on = [null_resource.app] # the apps namespace

  triggers = {
    manifest_sha    = filesha256("${path.module}/../k8s/apps/macon-agent-rbac.yaml")
    script_sha      = filesha256("${path.module}/../scripts/agent-kubeconfig.sh")
    app             = null_resource.app.id # recreated with the namespace / cluster
    manifest_path   = local.rbac
    kubeconfig_path = local.kubeconfig
    agent_config    = local.agent_kubeconfig
  }

  provisioner "local-exec" {
    command = <<-EOT
      set -e
      kubectl --kubeconfig ${local.kubeconfig} apply -f ${local.rbac}
      ${abspath("${path.module}/../scripts/agent-kubeconfig.sh")} ${local.kubeconfig} ${local.agent_kubeconfig}
    EOT
  }

  provisioner "local-exec" {
    when    = destroy
    command = "kubectl --kubeconfig ${self.triggers.kubeconfig_path} delete -f ${self.triggers.manifest_path} --ignore-not-found || true; rm -f ${self.triggers.agent_config}"
  }
}
