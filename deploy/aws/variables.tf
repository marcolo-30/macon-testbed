# --- account and access --------------------------------------------------------

variable "region" {
  description = "AWS region. Prices and instance availability depend on it."
  type        = string
  default     = "us-east-1"
}

variable "aws_profile" {
  description = "AWS CLI profile (~/.aws/config) used by the provider. null = the default credential chain."
  type        = string
  default     = null
}

variable "project" {
  description = "Value of the `project` tag on every resource, and prefix of their names."
  type        = string
  default     = "macon"
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,30}$", var.project))
    error_message = "project must be lowercase letters, digits and '-', at most 31 characters."
  }
}

variable "admin_cidr" {
  description = "The only network that reaches SSH, Grafana, Prometheus and the Kubernetes API, e.g. your public IP as 203.0.113.7/32. Required; 0.0.0.0/0 is refused (ejabberd and Prometheus have no TLS or auth)."
  type        = string
  validation {
    condition     = can(cidrhost(var.admin_cidr, 0)) && !contains(["0.0.0.0/0", "::/0"], var.admin_cidr)
    error_message = "admin_cidr must be a CIDR block such as 203.0.113.7/32, and not 0.0.0.0/0."
  }
}

variable "ssh_public_key" {
  description = "SSH public key (one line, e.g. the content of ~/.ssh/id_ed25519.pub) installed for the user ubuntu on every instance."
  type        = string
  validation {
    condition     = can(regex("^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp[0-9]+) ", var.ssh_public_key))
    error_message = "ssh_public_key must be an OpenSSH public key line (ssh-ed25519 ..., ssh-rsa ...)."
  }
}

# --- secrets (no defaults: set them in a git-ignored terraform.tfvars or TF_VAR_*) ---

variable "grafana_admin_password" {
  description = "Grafana admin password (GRAFANA_ADMIN_PASSWORD in the management VM's .env)."
  type        = string
  sensitive   = true
  validation {
    condition     = can(regex("^[A-Za-z0-9_.~+=@%-]{12,128}$", var.grafana_admin_password))
    error_message = "grafana_admin_password: 12-128 characters from A-Z a-z 0-9 _ . ~ + = @ % - (it is written into a .env file), e.g. openssl rand -hex 16."
  }
}

variable "xmpp_admin_password" {
  description = "ejabberd admin password (XMPP_ADMIN_PASS in the management VM's .env)."
  type        = string
  sensitive   = true
  validation {
    condition     = can(regex("^[A-Za-z0-9_.~+=@%-]{12,128}$", var.xmpp_admin_password))
    error_message = "xmpp_admin_password: 12-128 characters from A-Z a-z 0-9 _ . ~ + = @ % - (it is written into a .env file), e.g. openssl rand -hex 16."
  }
}

# --- testbed code --------------------------------------------------------------

variable "repo_url" {
  description = "Git repository cloned on the management VM (its compose.yaml runs the management plane)."
  type        = string
  default     = "https://github.com/marcolo-30/macon-testbed.git"
}

variable "git_ref" {
  description = "Branch, tag or commit SHA checked out on the management VM. Use a tag or SHA for reproducible runs."
  type        = string
  default     = "main"
}

variable "xmpp_domain" {
  description = "XMPP domain of the agents (XMPP_DOMAIN)."
  type        = string
  default     = "macon.local"
}

# --- continuum (same hierarchy variables as infra/) -----------------------------

variable "fog_count" {
  description = "Number of fog nodes (fog-1, fog-2, ...)."
  type        = number
  default     = 2
  validation {
    condition     = var.fog_count >= 1
    error_message = "fog_count must be at least 1 (every edge node hangs from a fog node)."
  }
}

variable "edges_per_fog" {
  description = "Edge nodes under each fog node. Total edge nodes = fog_count * edges_per_fog."
  type        = number
  default     = 2
  validation {
    condition     = var.edges_per_fog >= 1
    error_message = "edges_per_fog must be at least 1."
  }
}

variable "cloud_count" {
  description = "Number of cloud nodes (cloud-1, cloud-2, ...)."
  type        = number
  default     = 1
  validation {
    condition     = var.cloud_count >= 0
    error_message = "cloud_count cannot be negative."
  }
}

variable "tier_instance_types" {
  description = "EC2 instance type per tier. Defaults: Graviton (arm64) c7g with 1 / 2 / 4 vCPU, the same CPU ratio as the emulator's tier_profiles (1 / 2 / 4 CPUs), so the profile labels mean the same capacity. c7g is not burstable: no CPU credits that would change a node's speed during a run."
  type = object({
    edge  = string
    fog   = string
    cloud = string
  })
  default = {
    edge  = "c7g.medium" # 1 vCPU, 2 GiB
    fog   = "c7g.large"  # 2 vCPU, 4 GiB
    cloud = "c7g.xlarge" # 4 vCPU, 8 GiB
  }
}

variable "tier_profiles" {
  description = "continuum/profile label per tier. Same names as the emulator (rpi, gateway, vm) so scenario files and the agents' capacity table (profile -> cores) apply unchanged; change them together with the scenario's tier_profiles if you change the instance types."
  type = object({
    edge  = string
    fog   = string
    cloud = string
  })
  default = {
    edge  = "rpi"
    fog   = "gateway"
    cloud = "vm"
  }
}

variable "server_instance_type" {
  description = "k3s control plane (tainted NoSchedule, runs only system pods). Burstable is fine: it is not measured."
  type        = string
  default     = "t4g.small" # 2 vCPU (burstable), 2 GiB, arm64
}

variable "management_instance_type" {
  description = "Management VM (ejabberd, OTel Collector, Prometheus, Grafana, Loki, Alloy, image builds). x86_64 by default because the pinned ejabberd/ecs image digest in management/ejabberd/Dockerfile is amd64 only."
  type        = string
  default     = "t3.large" # 2 vCPU (burstable), 8 GiB, x86_64
}

variable "node_volume_gb" {
  description = "Root disk (gp3) of the control plane and of every node."
  type        = number
  default     = 20
}

variable "management_volume_gb" {
  description = "Root disk (gp3) of the management VM (container images, Prometheus history)."
  type        = number
  default     = 50
}

variable "k3s_version" {
  description = "k3s release installed on every node (INSTALL_K3S_VERSION). Default: the k3s of the emulator (rancher/k3s:v1.35.5-k3s1, k3d v5.9.0)."
  type        = string
  default     = "v1.35.5+k3s1"
  validation {
    condition     = can(regex("^v[0-9]+\\.[0-9]+\\.[0-9]+\\+k3s[0-9]+$", var.k3s_version))
    error_message = "k3s_version must look like v1.35.5+k3s1."
  }
}

# --- network -------------------------------------------------------------------

variable "vpc_cidr" {
  description = "CIDR block of the VPC."
  type        = string
  default     = "10.42.0.0/16"
}

variable "subnet_cidr" {
  description = "CIDR block of the single public subnet. Private IPs are fixed: control plane .10, management .11, nodes .20 onwards (worker order, edge-1 = .20)."
  type        = string
  default     = "10.42.1.0/24"
}

variable "availability_zone" {
  description = "Availability zone of the subnet. null = the first available one. One zone keeps the real RTT between nodes small (well under 1 ms), so the netem design values dominate."
  type        = string
  default     = null
}

variable "emulate_latency" {
  description = "Apply the design link profiles with tc netem on every node at boot (a systemd unit), as the emulator does. Default true, so results are comparable with the emulator. With it on, keep `emulate_latency: false` in the scenario's infra block (the rules are already there)."
  type        = bool
  default     = true
}

variable "link_profiles" {
  description = "Network profile between two nodes, by relation (same keys and defaults as infra/variables.tf). rtt_ms is split in half between the two ends (egress delay on each side); rate_mbit 0 = no limit. Design assumptions, not measurements."
  type = map(object({
    rtt_ms    = number
    jitter_ms = number
    loss_pct  = number
    rate_mbit = optional(number, 0)
  }))
  default = {
    "edge-fog-same"   = { rtt_ms = 10, jitter_ms = 1, loss_pct = 0.5, rate_mbit = 100 }
    "edge-fog-other"  = { rtt_ms = 30, jitter_ms = 3, loss_pct = 0.6, rate_mbit = 50 }
    "edge-edge-same"  = { rtt_ms = 20, jitter_ms = 2, loss_pct = 0.5, rate_mbit = 100 }
    "edge-edge-other" = { rtt_ms = 40, jitter_ms = 4, loss_pct = 0.7, rate_mbit = 50 }
    "fog-fog"         = { rtt_ms = 20, jitter_ms = 2, loss_pct = 0.1, rate_mbit = 100 }
    "cloud-fog"       = { rtt_ms = 40, jitter_ms = 2, loss_pct = 0.05, rate_mbit = 50 }
    "cloud-edge"      = { rtt_ms = 50, jitter_ms = 5, loss_pct = 0.5, rate_mbit = 20 }
    "cloud-cloud"     = { rtt_ms = 2, jitter_ms = 0.2, loss_pct = 0, rate_mbit = 1000 }
  }
  validation {
    condition     = alltrue([for k in ["edge-fog-same", "edge-fog-other", "edge-edge-same", "edge-edge-other", "fog-fog", "cloud-fog", "cloud-edge", "cloud-cloud"] : contains(keys(var.link_profiles), k)])
    error_message = "link_profiles needs every relation: edge-fog-same, edge-fog-other, edge-edge-same, edge-edge-other, fog-fog, cloud-fog, cloud-edge, cloud-cloud."
  }
}
