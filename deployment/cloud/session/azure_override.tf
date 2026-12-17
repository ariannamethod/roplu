# This override belongs only in a new, empty, disposable Roplu state.
resource "azurerm_linux_virtual_machine" "host" {
  lifecycle {
    prevent_destroy = false
  }
}
resource "azurerm_network_interface" "host" {
  lifecycle {
    prevent_destroy = false
  }
}
resource "azurerm_network_interface_security_group_association" "host" {
  lifecycle {
    prevent_destroy = false
  }
}
