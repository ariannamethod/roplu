# Review one private VM with Terraform

**Experimental, mock-tested only.** Each root describes one potentially
billable machine in an existing network. The default `create_host = false`
proposes no resources and returns null outputs with a valid `target`. Even
a disabled real configuration can contact the provider during planning.
Use the mock runner below for a review without cloud credentials.

If you already control a Docker host, use the [inventory examples](../terraform/README.md).
They work offline and create no infrastructure.

| Terraform root | Provider | Opt-in resources | Mock plans |
| --- | --- | --- | --- |
| [Amazon EC2](aws-private-host/README.md) | hashicorp/aws 6.28.0 | One EC2 instance with an encrypted root disk | 3 |
| [Google Compute Engine](gcp-private-host/README.md) | hashicorp/google 7.15.0 | One Shielded VM with an IPv4-only NIC | 4 |
| [Azure Linux VM](azure-private-host/README.md) | hashicorp/azurerm 4.57.0 | One VM, private NIC and association with an existing network security group | 4 |
| [Oracle Cloud Arm](oci-private-host/README.md) | oracle/oci 7.32.0 | One A1 Flex instance with a private VNIC | 4 |

The [temporary VM adapter](../../docs/provider-hosts.md#allocate-a-temporary-private-vm)
uses an isolated copy of these roots. It is an opt-in path with different
teardown semantics. Never place the session override into a permanent root.

## Run all 30 checks locally or in CI

Use Python 3.12+, Terraform 1.14.8 and curl on macOS or Linux. Run from
the repository root. The download option requests public provider ZIPs
from HashiCorp Releases and Oracle's GitHub releases.

```sh
python3 -I -B deployment/cloud/tests/check.py --download
```

For one root append `--only aws`, `--only gcp`, `--only azure` or
`--only oci`. For offline operation replace `--download` with
`--archives /absolute/path/to/archives`. Supply the original ZIPs together
in that directory, named `terraform-provider-NAME_VERSION_OS_ARCH.zip`,
for example `terraform-provider-google_7.15.0_linux_amd64.zip`.

The [runner](tests/check.py) uses a fresh home and disposable source copy
per root. It verifies the release ZIP against the committed
[dependency lock](https://developer.hashicorp.com/terraform/language/files/dependency-lock),
uses a local provider mirror and disables backend initialization. Terraform
may report an unauthenticated mirror installation because it does not
contact the registry for signatures during that step. The runner checks
the archive digest first and requires a read-only lock. It checks formatting,
validates the configuration, loads the provider schema and runs
[provider mocks](https://developer.hashicorp.com/terraform/language/tests/mocking)
in plan mode. Temporary providers are removed between roots.

The 15 cases run once with the permanent configuration and once with the
disposable session override. The fixtures exercise the disabled case, one private VM and drained
inventory, and rejected inputs. They do not verify quotas, access, API
acceptance, network isolation, image compatibility, successful boot or
billing. Keep these tests separate from live deployment credentials.

## Review a real proposal separately

1. Choose one root. Read its input and platform notes. Use an existing
   restricted network and a reviewed, version-specific Linux image with a
   private management path. Check routing, IPv6, firewall rules, default
   identities and egress independently. Lack of a public IPv4 address alone
   cannot isolate a host.
2. Prepare a private variable file outside the checkout. Use the structure
   of the selected root's `tests/host.tftest.hcl` with your own reviewed
   identifiers. A variable file contains the `target = { ... }` assignment
   without the outer test block. Do not use the synthetic values. Keep
   credentials out of code, images, inputs and instance metadata.
3. Review projected compute, disk, networking and retention charges, the
   exact scope and a cleanup plan. Isolate the Terraform state per host.
   Only an operator with approval for the selected cloud and costs should
   set `create_host = true` in that private file and review a real Terraform
   plan. Treat saved plans and state as sensitive. No recipe installs
   software, provisions login credentials automatically or runs tests.
4. After independently verifying the VM and image, inspect `instance_id`.
   Export `terraform output -json roplu_fleet` from the correct state.
   The output proposes one local worker `node` and slot `test-1` with
   `draining = true`. Transfer only that manifest to its intended machine.
   Follow [local inventory review](../../docs/fleet.md) using the host's
   own Docker engine, persistent local disk and state. Inspect `pending`
   before changes. A VM ID confers no execution capacity.
5. Check the local Docker image, engine identity, resource limits,
   heartbeat and health before deliberately resuming the worker. An
   unchanged drained manifest will request a drain at the next review.
   Qualify recovery using the [execution checks](../../docs/provider-matrix.md#evidence-required-for-execution-support).

## Retire the host

Drain admissions, resolve pending attempts and preserve verified evidence
and backups before an authorized teardown. All declared resources use
[`prevent_destroy`](https://developer.hashicorp.com/terraform/language/meta-arguments/lifecycle).
It can reject a later plan that turns creation off or replaces a host.
It applies while the resource block remains in configuration. It cannot
protect against external deletion. Review any removal of that protection
and the exact deletion plan separately. Never discard state as a cleanup
method. Verify the VM, disks and any created NICs are gone or intentionally
retained, and check remaining charges. No automatic expiry is configured.
