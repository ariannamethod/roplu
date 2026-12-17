# One existing Debian host running its own local Docker engine.
variable "host" {
  type        = any
  description = "Local test inventory for an existing Debian host."
  default = {
    node_id   = "debian-ci"
    max_slots = 2
    workers = [
      { id = "build", slots = ["build-1"], draining = false },
      { id = "check", slots = ["check-1"], draining = false }
    ]
  }
}

module "inventory" {
  source = "../../modules/fleet"
  host   = var.host
}

output "roplu_fleet" {
  value = module.inventory.roplu_fleet
}
