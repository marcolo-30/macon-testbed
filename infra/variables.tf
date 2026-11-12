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
