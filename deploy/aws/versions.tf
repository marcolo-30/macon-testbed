# Tested offline only: `terraform init -backend=false && terraform validate` with
# Terraform v1.17.2, hashicorp/aws v6.75.0 and hashicorp/random v3.9.1 (see
# .terraform.lock.hcl). Never planned or applied by the maintainers.
terraform {
  required_version = ">= 1.5.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.9"
    }
  }
}

provider "aws" {
  region  = var.region
  profile = var.aws_profile

  default_tags {
    tags = {
      project    = var.project
      managed-by = "terraform"
      component  = "macon-continuum"
    }
  }
}
