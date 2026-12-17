terraform {
  required_version = ">= 1.11.0, < 2.0.0"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "= 7.32.0"
    }
  }
}

variable "create_host" {
  type        = bool
  default     = false
  nullable    = false
  description = "Explicit opt-in to one potentially billable OCI Arm instance."
}

variable "target" {
  type = object({
    region              = string
    compartment_id      = string
    availability_domain = string
    image_id            = string
    subnet_id           = string
    nsg_id              = string
    node_id             = string
  })
  nullable = false
  validation {
    condition = try(
      can(regex("^[a-z]{2}-[a-z0-9]+-[0-9]+$", var.target.region)) &&
      can(regex("^ocid1[.]compartment[.]oc1[.][.][a-z0-9]+$", var.target.compartment_id)) &&
      can(regex("^[A-Za-z0-9]+:[A-Z0-9-]+-AD-[1-9][0-9]*$", var.target.availability_domain)) &&
      can(regex("^ocid1[.]image[.]oc1[.][a-z0-9-]+[.][a-z0-9]+$", var.target.image_id)) &&
      can(regex("^ocid1[.]subnet[.]oc1[.][a-z0-9-]+[.][a-z0-9]+$", var.target.subnet_id)) &&
      can(regex("^ocid1[.]networksecuritygroup[.]oc1[.][a-z0-9-]+[.][a-z0-9]+$", var.target.nsg_id)) &&
      length(distinct([for id in [var.target.image_id, var.target.subnet_id, var.target.nsg_id] : split(".", id)[3]])) == 1 &&
      can(regex("^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$", var.target.node_id)),
      false
    )
    error_message = "Supply a commercial region, compartment and availability domain, regional Arm image, private subnet and network security group OCIDs with matching region components, and a lowercase node name."
  }
}

provider "oci" {
  region = var.target.region
}

resource "oci_core_instance" "host" {
  count                               = var.create_host ? 1 : 0
  availability_domain                 = var.target.availability_domain
  compartment_id                      = var.target.compartment_id
  display_name                        = var.target.node_id
  shape                               = "VM.Standard.A1.Flex"
  is_pv_encryption_in_transit_enabled = true
  preserve_boot_volume                = false

  shape_config {
    ocpus         = 1
    memory_in_gbs = 6
  }

  source_details {
    source_type = "image"
    source_id   = var.target.image_id
  }

  create_vnic_details {
    subnet_id        = var.target.subnet_id
    nsg_ids          = [var.target.nsg_id]
    assign_public_ip = "false"
    assign_ipv6ip    = false
  }

  instance_options {
    are_legacy_imds_endpoints_disabled = true
  }

  freeform_tags = { Service = "roplu" }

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
  value = one(oci_core_instance.host[*].id)
}
