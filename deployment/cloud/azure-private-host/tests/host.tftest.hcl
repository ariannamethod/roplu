mock_provider "azurerm" {}

# Synthetic wire-format fixture with a zero-filled public component.
variables {
  target = {
    tenant_id                 = "11111111-1111-1111-1111-111111111111"
    subscription_id           = "00000000-0000-0000-0000-000000000000"
    resource_group_name       = "ci-private"
    location                  = "eastus"
    size                      = "Standard_D2s_v5"
    source_image_id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/ci-images/providers/Microsoft.Compute/galleries/fixtures/images/roplu/versions/1.2.3"
    subnet_id                 = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/ci-private/providers/Microsoft.Network/virtualNetworks/ci-vnet/subnets/private"
    network_security_group_id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/ci-private/providers/Microsoft.Network/networkSecurityGroups/ci-nsg"
    admin_public_key          = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    node_id                   = "ci-1"
  }
}

run "no_vm_by_default" {
  command = plan
  assert {
    condition     = length(azurerm_linux_virtual_machine.host) == 0 && length(azurerm_network_interface.host) == 0 && length(azurerm_network_interface_security_group_association.host) == 0 && output.roplu_fleet == null && output.instance_id == null
    error_message = "Default configuration must leave all resources and inventory absent."
  }
}

run "review_single_vm" {
  command = plan
  variables {
    create_host = true
  }
  assert {
    condition = (
      length(azurerm_linux_virtual_machine.host) == 1 &&
      length(azurerm_network_interface.host) == 1 &&
      length(azurerm_network_interface_security_group_association.host) == 1 &&
      azurerm_network_interface_security_group_association.host[0].network_security_group_id == var.target.network_security_group_id &&
      azurerm_network_interface.host[0].ip_configuration[0].subnet_id == var.target.subnet_id &&
      azurerm_network_interface.host[0].ip_configuration[0].public_ip_address_id == null &&
      azurerm_network_interface.host[0].ip_configuration[0].private_ip_address_version == "IPv4" &&
      !azurerm_network_interface.host[0].ip_forwarding_enabled &&
      azurerm_linux_virtual_machine.host[0].name == var.target.node_id &&
      azurerm_linux_virtual_machine.host[0].source_image_id == var.target.source_image_id &&
      azurerm_linux_virtual_machine.host[0].disable_password_authentication &&
      azurerm_linux_virtual_machine.host[0].secure_boot_enabled &&
      azurerm_linux_virtual_machine.host[0].vtpm_enabled &&
      one(azurerm_linux_virtual_machine.host[0].admin_ssh_key).public_key == var.target.admin_public_key
    )
    error_message = "Check the private interface, guest settings and target binding."
  }
  assert {
    condition = (
      output.roplu_fleet.node_id == var.target.node_id &&
      output.roplu_fleet.schema == "roplu.fleet.v1" &&
      output.roplu_fleet.backend == "local-docker" &&
      output.roplu_fleet.profile == "node-test" &&
      output.roplu_fleet.max_slots == 1 &&
      one(output.roplu_fleet.workers).id == "node" &&
      one(output.roplu_fleet.workers).draining &&
      one(one(output.roplu_fleet.workers).slots) == "test-1"
    )
    error_message = "One local Node test slot must start drained."
  }
}

run "reject_cross_subscription" {
  command = plan
  variables {
    create_host = true
    target      = merge(var.target, { subscription_id = "22222222-2222-2222-2222-222222222222" })
  }
  expect_failures = [var.target]
}

run "reject_non_public_key" {
  command = plan
  variables {
    create_host = true
    target      = merge(var.target, { admin_public_key = "invalid" })
  }
  expect_failures = [var.target]
}
