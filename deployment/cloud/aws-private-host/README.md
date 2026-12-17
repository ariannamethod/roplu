# Amazon EC2 · one operator-managed VM

**Preview with mock tests only.** This Terraform root can describe one billable EC2 instance. The [local inventory recipes](../../terraform/README.md) work with machines you already have. Start there for a first test.

## Validate without an account

Use Terraform 1.14.8 from this directory. Initialization downloads the [pinned AWS provider](https://registry.terraform.io/providers/hashicorp/aws/6.28.0/docs/resources/instance). The tests select a [mock provider](https://developer.hashicorp.com/terraform/language/tests/mocking) and use plan mode in every case. No credentials, cloud calls or stateful apply are needed for these tests.

```sh
terraform init -backend=false -input=false -lockfile=readonly
terraform validate
terraform test -filter=tests/host.tftest.hcl
```

Expect three passing tests. The default produces no instance or manifest. The opt-in test checks one private IPv4 configuration and a single drained slot. The invalid account test must fail input validation. The synthetic IDs in the tests are unusable outside the fixture.

## Requirements for a real deployment

1. The operator supplies an approved account ID, region, immutable AMI ID, instance type, private subnet ID, restricted security group ID and a node ID as `target`. Use a reviewed image with an independent management path, a local Docker daemon, the pinned Node image and a supported Roplu installation. This example supplies no login keys, bootstrap scripts, public service, ingress rules, storage backup or IAM role.
2. Independently verify subnet routing including IPv6, security group rules, image architecture and provenance, storage, recovery access and budget. Account allowlisting checks the selected account. Disabling a public IPv4 address alone cannot ensure network isolation. The root volume uses encryption. [IMDSv2](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configuring-instance-metadata-options.html) is required.
3. Keep your configuration, lock file and provider state in a durable private workspace. A real plan may contact AWS. Enable `create_host` only after cost and lifecycle review. Recheck the intended account, region, single instance, policies and proposed replacement actions. A real apply is outside the offline walkthrough. EC2 and storage may continue billing until decommissioned.
4. After a separately authorized creation, confirm the instance identity and health out of band. Extract only `roplu_fleet` and follow the [local worker review](../../../docs/fleet.md) on that host. Verify the daemon, heartbeat and eligible capacity before deliberately resuming `node`. Keep the reviewed desired configuration consistent with that decision. An instance ID, a healthy VM and a runnable worker are three different observations.
5. Before decommissioning, drain the worker, resolve reservations, retain evidence and backups and review the exact resources to remove. `prevent_destroy` protects planned replacements or deletion while the resource configuration is present. Turning the opt-in off can trip that guard. Never discard state or remove configuration to bypass review. Verify termination and retained volumes independently.

This recipe does not establish remote enrollment, execute a task, authorize deletion or certify any particular AMI.
