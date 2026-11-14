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

# ORDER MATTERS: workers[0] -> agent-0, workers[1] -> agent-1, ...
variable "workers" {
  description = "Worker nodes emulating the edge-fog-cloud continuum."
  type = list(object({
    tier   = string # edge | fog | cloud
    cpus   = number # CPU quota (cgroup)
    memory = string # memory limit, e.g. "1g", "512m"
  }))
  default = [
    { tier = "edge", cpus = 1, memory = "1g" },
    { tier = "fog", cpus = 2, memory = "2g" },
    { tier = "cloud", cpus = 4, memory = "4g" },
  ]
}

variable "links" {
  description = "Network profile between tiers. Each end applies rtt_ms / 2 as egress delay; jitter_ms and loss_pct are applied per direction."
  type = list(object({
    a         = string
    b         = string
    rtt_ms    = number
    jitter_ms = number
    loss_pct  = number
  }))
  default = [
    { a = "edge", b = "fog", rtt_ms = 10, jitter_ms = 1, loss_pct = 0.5 },
    { a = "fog", b = "cloud", rtt_ms = 40, jitter_ms = 2, loss_pct = 0.05 },
    { a = "edge", b = "cloud", rtt_ms = 50, jitter_ms = 5, loss_pct = 0.5 },
  ]
}
