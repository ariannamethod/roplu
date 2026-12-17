terraform {
  required_version = ">= 1.11.0, < 2.0.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 6.28.0"
    }
  }
}

variable "create_host" {
  type        = bool
  default     = false
  nullable    = false
  description = "Explicit opt-in to provision one billable VM in the supplied account."
}

variable "target" {
  type = object({
    account_id        = string
    region            = string
    ami_id            = string
    instance_type     = string
    subnet_id         = string
    security_group_id = string
    node_id           = string
  })
  nullable = false
  validation {
    condition = try(
      can(regex("^[0-9]{12}$", var.target.account_id)) &&
      can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]+$", var.target.region)) &&
      can(regex("^ami-[0-9a-f]{17}$", var.target.ami_id)) &&
      can(regex("^subnet-[0-9a-f]{17}$", var.target.subnet_id)) &&
      can(regex("^sg-[0-9a-f]{17}$", var.target.security_group_id)) &&
      can(regex("^[a-z0-9]+[.][a-z0-9]+$", var.target.instance_type)) &&
      can(regex("^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$", var.target.node_id)),
      false
    )
    error_message = "Supply the expected account, region, reviewed AMI, instance type, private subnet, restricted security group and node identifier."
  }
}

provider "aws" {
  region              = var.target.region
  allowed_account_ids = [var.target.account_id]
}

# Keep worker admission separate from VM creation. No code, keys or user data
# are sent to this machine. Use a prebuilt and independently verified image.
resource "aws_instance" "host" {
  count                       = var.create_host ? 1 : 0
  ami                         = var.target.ami_id
  instance_type               = var.target.instance_type
  subnet_id                   = var.target.subnet_id
  vpc_security_group_ids      = [var.target.security_group_id]
  associate_public_ip_address = false

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    encrypted = true
  }

  tags = {
    Name    = var.target.node_id
    Service = "roplu"
  }
  lifecycle {
    prevent_destroy = true
  }
}

module "inventory" {
  source = "../../terraform/modules/fleet"
  host = {
    node_id   = var.target.node_id
    max_slots = 1
    workers   = [{ id = "node", slots = ["test-1"], draining = true }]
  }
}

output "roplu_fleet" {
  description = "Proposed local inventory only. A plan is not evidence of host availability."
  value       = var.create_host ? module.inventory.roplu_fleet : null
}

output "instance_id" {
  value = one(aws_instance.host[*].id)
}
