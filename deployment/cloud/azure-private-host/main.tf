terraform {
  required_version = ">= 1.11.0, < 2.0.0"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "= 4.57.0"
    }
  }
}

variable "create_host" {
  type        = bool
  default     = false
  nullable    = false
  description = "Explicit opt-in to one billable Linux VM and its private network interface."
}

variable "target" {
  type = object({
    tenant_id                 = string
    subscription_id           = string
    resource_group_name       = string
    location                  = string
    size                      = string
    source_image_id           = string
    subnet_id                 = string
    network_security_group_id = string
    admin_public_key          = string
    node_id                   = string
  })
  nullable = false
  validation {
    condition = try(
      alltrue([for id in [var.target.tenant_id, var.target.subscription_id] :
        can(regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", id))
      ]) &&
      can(regex("^[A-Za-z0-9_.()-]{0,89}[A-Za-z0-9_()-]$", var.target.resource_group_name)) &&
      can(regex("^[a-z][a-z0-9]+$", var.target.location)) &&
      can(regex("^Standard_[A-Za-z0-9_-]+$", var.target.size)) &&
      alltrue([for id in [var.target.source_image_id, var.target.subnet_id, var.target.network_security_group_id] :
        startswith(id, "/subscriptions/${var.target.subscription_id}/resourceGroups/")
      ]) &&
      can(regex("^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft[.]Compute/galleries/[^/]+/images/[^/]+/versions/[0-9]+[.][0-9]+[.][0-9]+$", var.target.source_image_id)) &&
      can(regex("^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft[.]Network/virtualNetworks/[^/]+/subnets/[^/]+$", var.target.subnet_id)) &&
      can(regex("^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft[.]Network/networkSecurityGroups/[^/]+$", var.target.network_security_group_id)) &&
      can(regex("^ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}$", var.target.admin_public_key)) &&
      can(regex("^[a-z]([a-z0-9-]{0,55}[a-z0-9])?$", var.target.node_id)),
      false
    )
    error_message = "Supply the approved tenant and subscription, group, region, VM size, numbered gallery image, subnet and NSG in the same subscription, one unannotated Ed25519 public key and a lowercase node name."
  }
}

provider "azurerm" {
  features {}
  subscription_id                 = var.target.subscription_id
  tenant_id                       = var.target.tenant_id
  resource_provider_registrations = "none"
}

resource "azurerm_network_interface" "host" {
  count                 = var.create_host ? 1 : 0
  name                  = "${var.target.node_id}-nic"
  location              = var.target.location
  resource_group_name   = var.target.resource_group_name
  ip_forwarding_enabled = false

  ip_configuration {
    name                          = "private"
    subnet_id                     = var.target.subnet_id
    private_ip_address_version    = "IPv4"
    private_ip_address_allocation = "Dynamic"
  }

  tags = { Service = "roplu" }

  lifecycle {
    prevent_destroy = true
  }
}

resource "azurerm_network_interface_security_group_association" "host" {
  count                     = var.create_host ? 1 : 0
  network_interface_id      = azurerm_network_interface.host[count.index].id
  network_security_group_id = var.target.network_security_group_id

  lifecycle {
    prevent_destroy = true
  }
}

resource "azurerm_linux_virtual_machine" "host" {
  count                           = var.create_host ? 1 : 0
  name                            = var.target.node_id
  location                        = var.target.location
  resource_group_name             = var.target.resource_group_name
  size                            = var.target.size
  source_image_id                 = var.target.source_image_id
  network_interface_ids           = [azurerm_network_interface.host[count.index].id]
  admin_username                  = "ropluadmin"
  disable_password_authentication = true
  secure_boot_enabled             = true
  vtpm_enabled                    = true

  admin_ssh_key {
    username   = "ropluadmin"
    public_key = var.target.admin_public_key
  }

  os_disk {
    caching              = "ReadWrite"
    storage_account_type = "StandardSSD_LRS"
  }

  tags       = { Service = "roplu" }
  depends_on = [azurerm_network_interface_security_group_association.host]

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
  value = one(azurerm_linux_virtual_machine.host[*].id)
}
