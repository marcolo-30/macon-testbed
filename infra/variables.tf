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

# ORDER MATTERS only for the k3d container index: workers[0] -> agent-0, ...
# The logical `name` is what identifies a node in labels, metrics and the agent.
variable "workers" {
  description = "Worker nodes emulating the edge-fog-cloud continuum."
  type = list(object({
    name    = string                      # unique logical name, e.g. edge-1
    tier    = string                      # edge | fog | cloud
    profile = optional(string, "default") # hardware class, e.g. rpi, gateway, vm
    cpus    = number                      # CPU quota (cgroup)
    memory  = string                      # memory limit, e.g. "1g", "512m"
  }))
  default = [
    { name = "edge-1", tier = "edge", profile = "rpi", cpus = 1, memory = "1g" },
    { name = "fog-1", tier = "fog", profile = "gateway", cpus = 2, memory = "2g" },
    { name = "cloud-1", tier = "cloud", profile = "vm", cpus = 4, memory = "4g" },
  ]
}

variable "links" {
  description = "Network profile between logical nodes. Each end applies rtt_ms / 2 as egress delay; jitter_ms and loss_pct are applied per direction."
  type = list(object({
    a         = string
    b         = string
    rtt_ms    = number
    jitter_ms = number
    loss_pct  = number
  }))
  default = [
    { a = "edge-1", b = "fog-1", rtt_ms = 10, jitter_ms = 1, loss_pct = 0.5 },
    { a = "fog-1", b = "cloud-1", rtt_ms = 40, jitter_ms = 2, loss_pct = 0.05 },
    { a = "edge-1", b = "cloud-1", rtt_ms = 50, jitter_ms = 5, loss_pct = 0.5 },
  ]
}
