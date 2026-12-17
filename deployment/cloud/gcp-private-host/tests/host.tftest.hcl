mock_provider "google" {}

variables {
  target = {
    project_id      = "example-project"
    zone            = "us-central1-a"
    machine_type    = "e2-standard-2"
    subnetwork_name = "ci-private"
    image           = "projects/example-images/global/images/node-host-20260101"
    node_id         = "ci-1"
  }
}

run "no_vm_by_default" {
  command = plan
  assert {
    condition     = length(google_compute_instance.host) == 0 && output.roplu_fleet == null && output.instance_id == null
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
      length(google_compute_instance.host) == 1 &&
      google_compute_instance.host[0].name == var.target.node_id &&
      google_compute_instance.host[0].project == var.target.project_id &&
      google_compute_instance.host[0].zone == var.target.zone &&
      google_compute_instance.host[0].machine_type == var.target.machine_type &&
      google_compute_instance.host[0].boot_disk[0].initialize_params[0].image == var.target.image &&
      google_compute_instance.host[0].network_interface[0].subnetwork == "projects/example-project/regions/us-central1/subnetworks/ci-private" &&
      google_compute_instance.host[0].network_interface[0].stack_type == "IPV4_ONLY" &&
      length(google_compute_instance.host[0].network_interface[0].access_config) == 0 &&
      length(google_compute_instance.host[0].network_interface[0].ipv6_access_config) == 0 &&
      !google_compute_instance.host[0].can_ip_forward &&
      google_compute_instance.host[0].metadata["enable-oslogin"] == "TRUE" &&
      google_compute_instance.host[0].metadata["block-project-ssh-keys"] == "TRUE" &&
      google_compute_instance.host[0].shielded_instance_config[0].enable_secure_boot &&
      google_compute_instance.host[0].shielded_instance_config[0].enable_vtpm &&
      google_compute_instance.host[0].shielded_instance_config[0].enable_integrity_monitoring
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

run "reject_image_family" {
  command = plan
  variables {
    create_host = true
    target      = merge(var.target, { image = "projects/example-images/global/images/family/node-host" })
  }
  expect_failures = [var.target]
}

run "reject_bad_subnet" {
  command = plan
  variables {
    create_host = true
    target      = merge(var.target, { subnetwork_name = "other/network" })
  }
  expect_failures = [var.target]
}
