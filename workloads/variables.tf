variable "cluster_name" {
  description = "Name of the k3d cluster created by infra/."
  type        = string
  default     = "continuum"
}

variable "app_image" {
  description = "Image tag of the QoS app (built locally and imported into k3d)."
  type        = string
  default     = "qos-app:dev"
}
