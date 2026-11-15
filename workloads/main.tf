# Applications deployed on top of the plane under test (separate state from infra/).
# Requires the cluster to exist: run `make cluster-up` first.

locals {
  kubeconfig = abspath("${path.module}/../infra/.generated/kubeconfig-${var.cluster_name}.yaml")
  app_dir    = abspath("${path.module}/../apps/qos-app")
  manifest   = abspath("${path.module}/../k8s/apps/qos-app.yaml")
  k6_script  = abspath("${path.module}/../loadgen/qos-ramp.js")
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

# Load-generator script (k6) as a ConfigMap. Runs are launched with `make load-run`.
resource "null_resource" "loadgen" {
  depends_on = [null_resource.app]

  triggers = {
    script          = filesha256("${path.module}/../loadgen/qos-ramp.js")
    app             = null_resource.app.id # recreated whenever the namespace is recreated
    script_path     = local.k6_script
    kubeconfig_path = local.kubeconfig
  }

  provisioner "local-exec" {
    command = "kubectl --kubeconfig ${local.kubeconfig} -n apps create configmap k6-script --from-file=${local.k6_script} --dry-run=client -o yaml | kubectl --kubeconfig ${local.kubeconfig} apply -f -"
  }

  provisioner "local-exec" {
    when    = destroy
    command = "kubectl --kubeconfig ${self.triggers.kubeconfig_path} -n apps delete configmap/k6-script job/k6-ramp --ignore-not-found || true"
  }
}
