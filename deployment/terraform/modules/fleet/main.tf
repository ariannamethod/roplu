terraform {
  required_version = ">= 1.6.0"
}

# Keep the input uncoerced. Typed objects discard extra attributes and can
# silently turn an integer into an ID or a string into a boolean.
variable "host" {
  description = "One existing local Docker host with an explicit slot budget and worker inventory."
  type        = any
  nullable    = false

  validation {
    condition = try(
      length(keys(var.host)) == 3 &&
      var.host.node_id == tostring(var.host.node_id) &&
      can(regex("^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$", var.host.node_id)) &&
      var.host.max_slots == tonumber(var.host.max_slots) &&
      var.host.max_slots == floor(var.host.max_slots) &&
      var.host.max_slots >= 1 && var.host.max_slots <= 64 &&
      can(slice(var.host.workers, 0, 1)),
      false
    )
    error_message = "Roplu requires exactly node_id (a valid identifier), max_slots (integer 1–64) and a nonempty workers list."
  }

  validation {
    condition = try(alltrue([
      for worker in var.host.workers :
      length(setsubtract(keys(worker), ["id", "slots", "draining"])) == 0 &&
      worker.id == tostring(worker.id) &&
      can(regex("^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$", worker.id)) &&
      contains([true, false], try(worker.draining, false)) &&
      can(slice(worker.slots, 0, 1)) &&
      alltrue([
        for slot in worker.slots :
        slot == tostring(slot) && can(regex("^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$", slot))
      ])
    ]), false)
    error_message = "Roplu workers require id, a nonempty slots list and an optional boolean draining. IDs start with an ASCII letter or digit, then use letters, digits, underscore, dot or dash, up to 64 characters total."
  }

  validation {
    condition = try(
      length(distinct([for worker in var.host.workers : worker.id])) == length(var.host.workers) &&
      length(distinct(flatten([for worker in var.host.workers : worker.slots]))) == length(flatten([for worker in var.host.workers : worker.slots])) &&
      length(flatten([for worker in var.host.workers : worker.slots])) <= var.host.max_slots,
      false
    )
    error_message = "Roplu worker IDs and slot IDs must each be unique across this host. The total slot count must fit max_slots, including draining workers."
  }
}

output "roplu_fleet" {
  description = "Local inventory for one existing Roplu host. This output creates no resources."
  value = {
    schema    = "roplu.fleet.v1"
    backend   = "local-docker"
    profile   = "node-test"
    node_id   = var.host.node_id
    max_slots = var.host.max_slots
    workers = [for worker in var.host.workers : {
      id       = worker.id
      slots    = worker.slots
      draining = try(worker.draining, false)
    }]
  }
}
