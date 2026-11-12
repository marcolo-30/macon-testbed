terraform {
  required_version = ">= 1.5"

  required_providers {
    null  = { source = "hashicorp/null" }
    local = { source = "hashicorp/local" }
  }
}
