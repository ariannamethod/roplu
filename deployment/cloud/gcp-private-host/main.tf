terraform {
  required_version = ">= 1.11.0, < 2.0.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "= 7.15.0"
    }
  }
}

variable "create_host" {
  type        = bool
  default     = false
  nullable    = false
  description = "Explicit opt-in to one billable Compute Engine VM."
}

variable "target" {
  type = object({
    project_id      = string
    zone            = string
    machine_type    = string
    subnetwork_name = string
    image           = string
    node_id         = string
  })
  nullable = false
  validation {
    condition = try(
      can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.target.project_id)) &&
      can(regex("^[a-z]+-[a-z]+[0-9]+-[a-z]$", var.target.zone)) &&
      can(regex("^[a-z][a-z0-9-]{0,61}[a-z0-9]$", var.target.machine_type)) &&
      can(regex("^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$", var.target.subnetwork_name)) &&
      can(regex("^projects/[a-z][a-z0-9-]{4,28}[a-z0-9]/global/images/[a-z]([a-z0-9-]{0,61}[a-z0-9])?$", var.target.image)) &&
      can(regex("^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$", var.target.node_id)),
      false
    )
    error_message = "Supply a project ID, zone, machine type, existing subnet name, specific image path and lowercase VM name. Image family aliases are unsupported."
  }
}

locals {
  region = substr(var.target.zone, 0, length(var.target.zone) - 2)
}

provider "google" {
  project = var.target.project_id
  region  = local.region
  zone    = var.target.zone
}

resource "google_compute_instance" "host" {
  count          = var.create_host ? 1 : 0
  project        = var.target.project_id
  zone           = var.target.zone
  name           = var.target.node_id
  machine_type   = var.target.machine_type
  can_ip_forward = false

  boot_disk {
    auto_delete = true
    initialize_params {
      image = var.target.image
      type  = "pd-balanced"
    }
  }

  # Without an access_config block the VM requests no external IPv4 address.
  network_interface {
    stack_type = "IPV4_ONLY"
    subnetwork = "projects/${var.target.project_id}/regions/${local.region}/subnetworks/${var.target.subnetwork_name}"
  }

  metadata = {
    enable-oslogin         = "TRUE"
    block-project-ssh-keys = "TRUE"
  }

  shielded_instance_config {
    enable_secure_boot          = true
    enable_vtpm                 = true
    enable_integrity_monitoring = true
  }

  labels = { service = "roplu" }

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
  value = one(google_compute_instance.host[*].id)
}
