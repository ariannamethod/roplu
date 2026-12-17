# One existing Mac with Docker Desktop. These values only describe inventory.
variable "host" {
  type        = any
  description = "Local development inventory for an existing Mac."
  default = {
    node_id   = "dev-mac"
    max_slots = 2
    workers = [
      { id = "node", slots = ["test-1", "test-2"], draining = false }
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
