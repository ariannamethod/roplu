# The map keys select separate manifests. Every host retains its own state.
variable "hosts" {
  type        = any
  description = "One inventory per existing host, keyed by node_id."
  default = {
    dev-mac = {
      node_id   = "dev-mac"
      max_slots = 2
      workers   = [{ id = "node", slots = ["test-1", "test-2"], draining = false }]
    }
    debian-ci = {
      node_id   = "debian-ci"
      max_slots = 2
      workers = [
        { id = "build", slots = ["build-1"], draining = false },
        { id = "check", slots = ["check-1"], draining = false }
      ]
    }
  }

  validation {
    condition = try(
      length(keys(var.hosts)) > 0 &&
      alltrue([for name, host in var.hosts : name == host.node_id]),
      false
    )
    error_message = "Roplu needs a nonempty host map keyed by node_id."
  }
}

module "inventory" {
  source   = "../../modules/fleet"
  for_each = var.hosts
  host     = each.value
}

output "roplu_fleet" {
  description = "Select the value for one node_id before passing the manifest to that host."
  value       = { for name, inventory in module.inventory : name => inventory.roplu_fleet }
}
