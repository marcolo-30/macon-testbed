# MACON continuum on AWS: one EC2 instance per logical node (k3s agents labelled
# continuum/*), a tainted k3s control plane, and a management VM that runs this
# repository's compose.yaml (ejabberd, OTel Collector, Prometheus, Grafana, ...).
# Written to be correct by construction; validated offline only (README.md).

# Nodes and links generated from the hierarchy exactly like infra/main.tf:
# edges first (edge-1 hangs from fog-1), then fogs, then clouds.
locals {
  edge_nodes = [
    for i in range(var.fog_count * var.edges_per_fog) : {
      name   = "edge-${i + 1}"
      tier   = "edge"
      parent = "fog-${floor(i / var.edges_per_fog) + 1}"
    }
  ]
  fog_nodes   = [for i in range(var.fog_count) : { name = "fog-${i + 1}", tier = "fog", parent = "" }]
  cloud_nodes = [for i in range(var.cloud_count) : { name = "cloud-${i + 1}", tier = "cloud", parent = "" }]
  nodes       = concat(local.edge_nodes, local.fog_nodes, local.cloud_nodes)
  node_by     = { for n in local.nodes : n.name => n }

  # Fixed private IPs, known at plan time (the netem rules of a node need its peers' IPs)
  server_ip = cidrhost(var.subnet_cidr, 10)
  mgmt_ip   = cidrhost(var.subnet_cidr, 11)
  node_ip   = { for i, n in local.nodes : n.name => cidrhost(var.subnet_cidr, 20 + i) }

  # Hierarchy group: the fog an edge hangs from, the fog itself, none for cloud
  group = { for n in local.nodes : n.name => n.tier == "edge" ? n.parent : (n.tier == "fog" ? n.name : "") }

  pairs = flatten([
    for i, a in local.nodes : [
      for j, b in local.nodes : {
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
  links = [for p in local.pairs : merge({ a = p.a, b = p.b, relation = p.key }, var.link_profiles[p.key])]

  # node -> "peer_ip:delay_ms:jitter_ms:loss_pct:rate_mbit" (each end delays its egress by rtt/2)
  netem_specs = {
    for n in local.nodes : n.name => [
      for l in local.links :
      "${local.node_ip[l.a == n.name ? l.b : l.a]}:${l.rtt_ms / 2}:${l.jitter_ms}:${l.loss_pct}:${l.rate_mbit}"
      if l.a == n.name || l.b == n.name
    ]
  }

  labels = {
    for n in local.nodes : n.name => merge(
      {
        "continuum/name"    = n.name
        "continuum/tier"    = n.tier
        "continuum/profile" = var.tier_profiles[n.tier]
        "continuum/type"    = "aws"
      },
      n.parent != "" ? { "continuum/parent" = n.parent } : {}
    )
  }

  registry = "${local.mgmt_ip}:5000"
  # registry:2 index digest, from `docker buildx imagetools inspect registry:2` (2026-12-12)
  registry_image  = "registry:2@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373"
  registries_yaml = <<-EOT
    mirrors:
      "${local.registry}":
        endpoint:
          - "http://${local.registry}"
  EOT

  netem_script = file("${path.module}/templates/macon-netem.sh")
  name         = var.project
}

# --- images ----------------------------------------------------------------------

locals {
  instance_types = toset(concat(values(var.tier_instance_types), [var.server_instance_type, var.management_instance_type]))
}

data "aws_ec2_instance_type" "this" {
  for_each      = local.instance_types
  instance_type = each.value
}

locals {
  # EC2 says arm64 / x86_64; Ubuntu image names say arm64 / amd64
  arch_of   = { for t, d in data.aws_ec2_instance_type.this : t => contains(d.supported_architectures, "arm64") ? "arm64" : "amd64" }
  tier_arch = distinct([for t in ["edge", "fog", "cloud"] : local.arch_of[var.tier_instance_types[t]] if t != "cloud" || var.cloud_count > 0])
}

# Ubuntu 24.04 LTS (Canonical's account), one image per architecture in use
data "aws_ami" "ubuntu" {
  for_each    = toset(values(local.arch_of))
  most_recent = true
  owners      = ["099720109477"]

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-${each.value}-server-*"]
  }
  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
  filter {
    name   = "architecture"
    values = [each.value == "arm64" ? "arm64" : "x86_64"]
  }
}

# --- network ---------------------------------------------------------------------

data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = "${local.name}-vpc", project = var.project }
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${local.name}-igw", project = var.project }
}

# One public subnet: every instance has a public address for outbound traffic
# (packages, k3s, images) without a NAT gateway; inbound is limited by the
# security groups below.
resource "aws_subnet" "this" {
  vpc_id                  = aws_vpc.this.id
  cidr_block              = var.subnet_cidr
  availability_zone       = coalesce(var.availability_zone, data.aws_availability_zones.available.names[0])
  map_public_ip_on_launch = true
  tags                    = { Name = "${local.name}-subnet", project = var.project }
}

resource "aws_route_table" "this" {
  vpc_id = aws_vpc.this.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
  tags = { Name = "${local.name}-rt", project = var.project }
}

resource "aws_route_table_association" "this" {
  subnet_id      = aws_subnet.this.id
  route_table_id = aws_route_table.this.id
}

# --- security groups ----------------------------------------------------------

# Management VM: admin reaches SSH / Grafana / Prometheus; cluster nodes push
# telemetry (OTLP 4317), talk XMPP (5222), query Prometheus (9090, the agents)
# and pull images from the registry (5000).
resource "aws_security_group" "mgmt" {
  name        = "${local.name}-mgmt"
  description = "MACON management VM"
  vpc_id      = aws_vpc.this.id
  tags        = { Name = "${local.name}-mgmt", project = var.project }
}

resource "aws_vpc_security_group_ingress_rule" "mgmt_admin" {
  for_each          = { ssh = 22, grafana = 3000, prometheus = 9090 }
  security_group_id = aws_security_group.mgmt.id
  description       = "admin ${each.key}"
  cidr_ipv4         = var.admin_cidr
  ip_protocol       = "tcp"
  from_port         = each.value
  to_port           = each.value
}

resource "aws_vpc_security_group_ingress_rule" "mgmt_from_cluster" {
  for_each                     = { otlp = 4317, xmpp = 5222, prometheus = 9090, registry = 5000 }
  security_group_id            = aws_security_group.mgmt.id
  description                  = "cluster ${each.key}"
  referenced_security_group_id = aws_security_group.cluster.id
  ip_protocol                  = "tcp"
  from_port                    = each.value
  to_port                      = each.value
}

resource "aws_vpc_security_group_egress_rule" "mgmt_all" {
  security_group_id = aws_security_group.mgmt.id
  description       = "outbound"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}

# Cluster (control plane + nodes): everything between members (k3s API, kubelet,
# flannel VXLAN, hostPorts); SSH and the k8s API from the management VM (jump
# host, macon CLI).
resource "aws_security_group" "cluster" {
  name        = "${local.name}-cluster"
  description = "MACON k3s control plane and continuum nodes"
  vpc_id      = aws_vpc.this.id
  tags        = { Name = "${local.name}-cluster", project = var.project }
}

resource "aws_vpc_security_group_ingress_rule" "cluster_self" {
  security_group_id            = aws_security_group.cluster.id
  description                  = "cluster members"
  referenced_security_group_id = aws_security_group.cluster.id
  ip_protocol                  = "-1"
}

resource "aws_vpc_security_group_ingress_rule" "cluster_from_mgmt" {
  for_each                     = { ssh = 22, k8s-api = 6443 }
  security_group_id            = aws_security_group.cluster.id
  description                  = "management ${each.key}"
  referenced_security_group_id = aws_security_group.mgmt.id
  ip_protocol                  = "tcp"
  from_port                    = each.value
  to_port                      = each.value
}

resource "aws_vpc_security_group_egress_rule" "cluster_all" {
  security_group_id = aws_security_group.cluster.id
  description       = "outbound"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}

# Kubernetes API from the admin network (control plane only)
resource "aws_security_group" "api" {
  name        = "${local.name}-api"
  description = "MACON Kubernetes API from admin_cidr"
  vpc_id      = aws_vpc.this.id
  tags        = { Name = "${local.name}-api", project = var.project }
}

resource "aws_vpc_security_group_ingress_rule" "api_admin" {
  security_group_id = aws_security_group.api.id
  description       = "admin k8s API"
  cidr_ipv4         = var.admin_cidr
  ip_protocol       = "tcp"
  from_port         = 6443
  to_port           = 6443
}

# --- shared --------------------------------------------------------------------

resource "aws_key_pair" "this" {
  key_name   = "${local.name}-key"
  public_key = var.ssh_public_key
  tags       = { project = var.project }
}

# Join token of the k3s agents. Stored in the Terraform state and in the user
# data of the instances: keep the state private.
resource "random_password" "k3s_token" {
  length  = 48
  special = false
}

# Stable public addresses: the control plane's goes into its TLS certificate
# (--tls-san), the management VM's into the Grafana URL.
resource "aws_eip" "server" {
  domain = "vpc"
  tags   = { Name = "${local.name}-server", project = var.project }
}

resource "aws_eip" "mgmt" {
  domain = "vpc"
  tags   = { Name = "${local.name}-mgmt", project = var.project }
}

# --- management VM -------------------------------------------------------------

resource "aws_instance" "mgmt" {
  ami                    = data.aws_ami.ubuntu[local.arch_of[var.management_instance_type]].id
  instance_type          = var.management_instance_type
  subnet_id              = aws_subnet.this.id
  private_ip             = local.mgmt_ip
  key_name               = aws_key_pair.this.key_name
  vpc_security_group_ids = [aws_security_group.mgmt.id]

  user_data_replace_on_change = true
  user_data = templatefile("${path.module}/templates/mgmt.sh.tftpl", {
    repo_url               = var.repo_url
    git_ref                = var.git_ref
    xmpp_domain            = var.xmpp_domain
    xmpp_admin_password    = var.xmpp_admin_password
    grafana_admin_password = var.grafana_admin_password
    registry               = local.registry
    registry_image         = local.registry_image
    kubectl_version        = regex("^v[0-9]+\\.[0-9]+\\.[0-9]+", var.k3s_version)
    kubectl_arch           = local.arch_of[var.management_instance_type]
  })

  root_block_device {
    volume_type = "gp3"
    volume_size = var.management_volume_gb
    encrypted   = true
  }
  metadata_options {
    http_tokens = "required"
  }
  tags = { Name = "${local.name}-mgmt", project = var.project, role = "management" }
}

resource "aws_eip_association" "mgmt" {
  instance_id   = aws_instance.mgmt.id
  allocation_id = aws_eip.mgmt.id
}

# --- k3s control plane ------------------------------------------------------------

resource "aws_instance" "server" {
  ami                    = data.aws_ami.ubuntu[local.arch_of[var.server_instance_type]].id
  instance_type          = var.server_instance_type
  subnet_id              = aws_subnet.this.id
  private_ip             = local.server_ip
  key_name               = aws_key_pair.this.key_name
  vpc_security_group_ids = [aws_security_group.cluster.id, aws_security_group.api.id]

  user_data_replace_on_change = true
  user_data = templatefile("${path.module}/templates/server.sh.tftpl", {
    k3s_version     = var.k3s_version
    k3s_token       = random_password.k3s_token.result
    server_ip       = local.server_ip
    public_ip       = aws_eip.server.public_ip
    registries_yaml = local.registries_yaml
  })

  root_block_device {
    volume_type = "gp3"
    volume_size = var.node_volume_gb
    encrypted   = true
  }
  metadata_options {
    http_tokens = "required"
  }
  tags = { Name = "${local.name}-server", project = var.project, role = "control-plane" }

  lifecycle {
    precondition {
      condition     = length(local.nodes) >= 2 && length(local.nodes) <= 16
      error_message = "The continuum needs between 2 and 16 nodes (tc prio supports at most 16 bands, one per peer), as in the emulator."
    }
    precondition {
      condition     = length(local.tier_arch) == 1
      error_message = "tier_instance_types mix CPU architectures (${join(", ", local.tier_arch)}): the app and agent images are built for one architecture. Use one family for every tier."
    }
  }
}

resource "aws_eip_association" "server" {
  instance_id   = aws_instance.server.id
  allocation_id = aws_eip.server.id
}

# --- continuum nodes ----------------------------------------------------------------

resource "aws_instance" "node" {
  for_each = local.node_by

  ami                    = data.aws_ami.ubuntu[local.arch_of[var.tier_instance_types[each.value.tier]]].id
  instance_type          = var.tier_instance_types[each.value.tier]
  subnet_id              = aws_subnet.this.id
  private_ip             = local.node_ip[each.key]
  key_name               = aws_key_pair.this.key_name
  vpc_security_group_ids = [aws_security_group.cluster.id]

  user_data_replace_on_change = true
  user_data = templatefile("${path.module}/templates/node.sh.tftpl", {
    k3s_version     = var.k3s_version
    k3s_token       = random_password.k3s_token.result
    server_ip       = local.server_ip
    node_name       = each.key
    node_ip         = local.node_ip[each.key]
    node_labels     = join(" ", [for k, v in local.labels[each.key] : "--node-label ${k}=${v}"])
    registries_yaml = local.registries_yaml
    emulate_latency = var.emulate_latency
    netem_specs     = join(" ", local.netem_specs[each.key])
    netem_script    = local.netem_script
  })

  root_block_device {
    volume_type = "gp3"
    volume_size = var.node_volume_gb
    encrypted   = true
  }
  metadata_options {
    http_tokens = "required"
  }
  tags = {
    Name    = "${local.name}-${each.key}"
    project = var.project
    role    = "continuum-node"
    tier    = each.value.tier
  }

  depends_on = [aws_instance.server]
}
