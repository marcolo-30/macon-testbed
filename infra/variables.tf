variable "cluster_name" {
  description = "Name of the k3d cluster."
  type        = string
  default     = "continuum"
}

variable "docker_network" {
  description = "Existing Docker network shared with the management plane."
  type        = string
  default     = "macon_default"
}

variable "fog_count" {
  description = "Number of fog nodes (fog-1, fog-2, ...)."
  type        = number
  default     = 1
  validation {
    condition     = var.fog_count >= 1
    error_message = "fog_count must be at least 1 (every edge node hangs from a fog node)."
  }
}

variable "edges_per_fog" {
  description = "Edge nodes under each fog node. Total edge nodes = fog_count * edges_per_fog."
  type        = number
  default     = 1
  validation {
    condition     = var.edges_per_fog >= 1
    error_message = "edges_per_fog must be at least 1 (the QoS app is pinned to edge-1)."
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

variable "tier_profiles" {
  description = "Hardware profile applied to every node of a tier (CPU quota and memory ceiling)."
  type = map(object({
    profile   = string
    cpus      = number
    memory_mb = number
  }))
  default = {
    edge  = { profile = "rpi", cpus = 1, memory_mb = 1024 }
    fog   = { profile = "gateway", cpus = 2, memory_mb = 2048 }
    cloud = { profile = "vm", cpus = 4, memory_mb = 4096 }
  }
}

variable "link_profiles" {
  description = "Network profile between two nodes, by relation. Keys: edge-fog-same (edge and its own fog), edge-fog-other, edge-edge-same (siblings under one fog), edge-edge-other, fog-fog, cloud-fog, cloud-edge, cloud-cloud. rtt_ms is split in half between the two ends (egress delay on each side). rate_mbit limits the bandwidth of the link in each direction (0 = no limit). Values are design assumptions, not measurements."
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
}

variable "ram_budget_mb" {
  description = "Safety limit: the memory ceilings of all workers must add up to at most this value."
  type        = number
  default     = 9000
}

# Advanced overrides. When set, they replace the generated nodes / links.
variable "workers" {
  description = "Explicit worker list (name, tier, profile, cpus, memory, parent). Overrides the counts."
  type = list(object({
    name    = string
    tier    = string
    profile = optional(string, "default")
    cpus    = number
    memory  = string
    parent  = optional(string, "")
  }))
  default = null
}

variable "links" {
  description = "Explicit link list between logical node names. Overrides link_profiles."
  type = list(object({
    a         = string
    b         = string
    rtt_ms    = number
    jitter_ms = number
    loss_pct  = number
    rate_mbit = optional(number, 0)
  }))
  default = null
}
