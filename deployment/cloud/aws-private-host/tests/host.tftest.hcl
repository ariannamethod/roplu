mock_provider "aws" {}

variables {
  target = {
    account_id        = "000000000000"
    region            = "us-east-1"
    ami_id            = "ami-00000000000000000"
    instance_type     = "t3.small"
    subnet_id         = "subnet-00000000000000000"
    security_group_id = "sg-00000000000000000"
    node_id           = "ci-1"
  }
}

run "no_vm_by_default" {
  command = plan

  assert {
    condition     = length(aws_instance.host) == 0 && output.roplu_fleet == null && output.instance_id == null
    error_message = "Default config must not commission a host or advertise inventory."
  }
}

run "review_single_vm" {
  command = plan
  variables {
    create_host = true
  }
  assert {
    condition = (
      length(aws_instance.host) == 1 &&
      aws_instance.host[0].ami == var.target.ami_id &&
      aws_instance.host[0].subnet_id == var.target.subnet_id &&
      one(aws_instance.host[0].vpc_security_group_ids) == var.target.security_group_id &&
      aws_instance.host[0].associate_public_ip_address == false &&
      aws_instance.host[0].metadata_options[0].http_tokens == "required" &&
      aws_instance.host[0].root_block_device[0].encrypted
    )
    error_message = "Check VM scope and host settings."
  }
  assert {
    condition = (
      output.roplu_fleet.node_id == var.target.node_id &&
      output.roplu_fleet.schema == "roplu.fleet.v1" &&
      output.roplu_fleet.max_slots == 1 &&
      one(output.roplu_fleet.workers).draining &&
      one(one(output.roplu_fleet.workers).slots) == "test-1"
    )
    error_message = "First registration should stay drained."
  }
}

run "invalid_account" {
  command = plan
  variables {
    target = {
      account_id        = "unknown"
      region            = "us-east-1"
      ami_id            = "ami-00000000000000000"
      instance_type     = "t3.small"
      subnet_id         = "subnet-00000000000000000"
      security_group_id = "sg-00000000000000000"
      node_id           = "ci-1"
    }
  }
  expect_failures = [var.target]
}
