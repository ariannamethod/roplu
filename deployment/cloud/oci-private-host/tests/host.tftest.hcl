mock_provider "oci" {}

variables {
  target = {
    region              = "us-ashburn-1"
    compartment_id      = "ocid1.compartment.oc1..example"
    availability_domain = "test:US-ASHBURN-AD-1"
    image_id            = "ocid1.image.oc1.iad.example"
    subnet_id           = "ocid1.subnet.oc1.iad.example"
    nsg_id              = "ocid1.networksecuritygroup.oc1.iad.example"
    node_id             = "ci-1"
  }
}

run "no_vm_by_default" {
  command = plan
  assert {
    condition     = length(oci_core_instance.host) == 0 && output.roplu_fleet == null && output.instance_id == null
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
      length(oci_core_instance.host) == 1 &&
      oci_core_instance.host[0].display_name == var.target.node_id &&
      oci_core_instance.host[0].compartment_id == var.target.compartment_id &&
      oci_core_instance.host[0].availability_domain == var.target.availability_domain &&
      oci_core_instance.host[0].shape == "VM.Standard.A1.Flex" &&
      oci_core_instance.host[0].shape_config[0].ocpus == 1 &&
      oci_core_instance.host[0].shape_config[0].memory_in_gbs == 6 &&
      oci_core_instance.host[0].source_details[0].source_id == var.target.image_id &&
      oci_core_instance.host[0].create_vnic_details[0].subnet_id == var.target.subnet_id &&
      one(oci_core_instance.host[0].create_vnic_details[0].nsg_ids) == var.target.nsg_id &&
      oci_core_instance.host[0].create_vnic_details[0].assign_public_ip == "false" &&
      !oci_core_instance.host[0].create_vnic_details[0].assign_ipv6ip &&
      oci_core_instance.host[0].instance_options[0].are_legacy_imds_endpoints_disabled &&
      oci_core_instance.host[0].is_pv_encryption_in_transit_enabled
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

run "reject_mismatched_region" {
  command = plan
  variables {
    create_host = true
    target      = merge(var.target, { nsg_id = "ocid1.networksecuritygroup.oc1.phx.example" })
  }
  expect_failures = [var.target]
}

run "reject_non_image" {
  command = plan
  variables {
    create_host = true
    target      = merge(var.target, { image_id = "ocid1.instance.oc1.iad.example" })
  }
  expect_failures = [var.target]
}
