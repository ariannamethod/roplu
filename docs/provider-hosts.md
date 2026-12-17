# Run one Node.js test on a trusted host

The host adapter supports a temporary worker on an existing NAS or Debian machine, an existing [paired host](peers.md), or a disposable private VM. All paths need a trusted Docker engine, a verified SSH destination and the [pinned Node image](install.md#run-the-included-test) already on the host. A provider inventory entry never grants execution.

**Evidence.** A disposable x86-64 NAS run used real SSH, a transferred Python runtime and a real Docker engine. It returned a verified custom test result, revoked the temporary pairing and left zero test containers. A separate Docker run simulated a lost transport reply and recovered the original job. The Terraform VM plus SSH and DigitalOcean paths have fixture coverage only. Provisioning checks for isolated Python guests are a separate execution mode.

## Use a temporary worker on an existing machine

Choose `nas` or `debian`. Use an ordinary non-root operator with private Docker access, a known SSH host key and no concurrent jobs that would make one additional test unsafe. The Linux machine must have `tar`, `sha256sum` and Python 3.12+. The account must be allowed to run the approved test. For a host without Python 3.12, you can also supply an **independently reviewed** CPython distribution using both `runtime_archive` (absolute local path to a gzip tarball with a single parent directory containing `bin/python3`) and `runtime_sha256` (lowercase SHA-256). The remote account will run those binaries. Confirm the target CPU and OS first.

Save this as a private configuration file. Replace the alias with your trusted SSH alias or `user@host`.

```json
{"mode":"disposable-ssh","ssh":"lab-nas"}
```

Use one UTF-8 CommonJS source file. Review all of it before sending it to the machine. Roplu stages it as `job.test.cjs`. This mode transfers the test, the Python worker source, and the optional runtime over SSH. Each transfer is verified before extraction. The temporary peer uses its own private home subdirectory and SQLite state. It leaves any existing Roplu installation and other pairings alone.

From the full checkout, run the following with Python 3.12+. Keep the provider home private. Reusing the same key reopens its journal.

```sh
export PYTHONPATH=src
export state="$HOME/.roplu-providers"
python3 -m roplu.providers --home "$state" plan nas \
  --config host.json --test job.test.cjs --key reviewed-nas-1
```

Check the target, data transfer, cost, image, timeout and removal procedure. The plan digest binds the inputs. It does not verify provider access or estimate charges. After approval, replace `REVIEWED_DIGEST` with the plan's `approve` value.

```sh
python3 -m roplu.providers --home "$state" run nas \
  --config host.json --test job.test.cjs --key reviewed-nas-1 \
  --approve REVIEWED_DIGEST
```

Look for `result=passed` and `cleanup=confirmed` separately. The private run directory includes `execution.json` when a released worker record is available. On a missed reply the adapter looks up the original operation in the controller database. It checks that job against its bound worker before accepting the result. Once no work remains, it revokes the temporary pairing, verifies the directory marker, deletes only that directory and checks its absence through a separate SSH connection.

## Reuse an enrolled NAS or Debian peer

```json
{"controller":"/absolute/path/to/controller-home","peer":"lab-one"}
```

Roplu verifies the existing pairing, platform, heartbeat and available slot. The operator must have approved the same workload under the remote [approved directory](peers.md#4-approve-a-different-test) with the name `job.test.cjs`. This mode sends its revision alone. The peer and its installation remain available after the attempt is released. Do not change controller state or replace its database during an operation.

To select the built-in self-test on any host, add `"builtin":true` and use exactly the bytes produced below. This preserves its original `sum.test.cjs` identity.

```sh
python3 -c 'import json,sys; from roplu.execution.workload import demo; sys.stdout.buffer.write(next(iter(json.loads(demo()).values())).encode())' > smoke.test.cjs
```

## Allocate a temporary private VM

Use only an authorized billable account, an existing restricted network with a trusted SSH route, and an approved image with a fresh [peer installation](../deployment/peer/README.md), Docker and the cached Node image. Keep the image free of old controller bindings, credentials and previous state. Arrange verified host keys for private addresses in advance. The controller refuses unknown SSH keys and only pairs RFC 1918 IPv4 addresses. Use preapproved test files as for a paired peer or use the built-in test.

Supply `{"user":"operator","builtin":true,"target":{...}}`. The VM adapter supplies the generated run name as `node_id`. Fill in all other `target` fields from your chosen example using your own reviewed identifiers. Never enter credentials in the JSON. Azure uses `ropluadmin`. For CLI provisioning select `--timeout 900` on both commands if needed. Timeout limits apply per operation. The peer test itself has a fixed 120-second limit.

| Platform | Provisioning input |
| --- | --- |
| `aws-ec2` | [AMI, account, region, size, subnet and security group](../deployment/cloud/aws-private-host/tests/host.tftest.hcl) |
| `gcp-compute` | [Project, zone, image, machine type and subnet](../deployment/cloud/gcp-private-host/tests/host.tftest.hcl) |
| `azure-vm` | [Tenant, subscription, location, gallery image, VM, key and network](../deployment/cloud/azure-private-host/tests/host.tftest.hcl) |
| `oci` | [A1 Flex, region, compartment, availability domain, image and network](../deployment/cloud/oci-private-host/tests/host.tftest.hcl) |
| `digitalocean` | `vpc_uuid`, numeric `image`, `region`, `size` and numeric `ssh_key_id`, all as strings |

Use Terraform 1.14.8 for the first four entries. The CLI installs pinned providers in a new local directory for each session. The [permanent templates](../deployment/cloud/README.md) retain their destruction guards. A small [override file](https://developer.hashicorp.com/terraform/language/files/override) enables teardown in the disposable copy only. Do not copy an override into a managed infrastructure directory. Roplu checks the [saved plans](https://developer.hashicorp.com/terraform/cli/commands/plan) against allowed addresses and actions. For deletion it checks resource IDs and names, including the Azure NIC and network association. It checks for empty local state and queries the provider again with a refresh-only plan against a copy of the original IDs. It never applies this last plan.

DigitalOcean needs `doctl` supporting [private-only Droplet creation](https://docs.digitalocean.com/reference/doctl/reference/compute/droplet/create/). Use a VPC that supports private-only Droplets. The operator in the reviewed image needs its own trusted access. The supplied key ID is a platform boot requirement. Roplu uses the existing CLI account, requests no public networking, backups, extra volumes or agent, checks the private address and [deletes](https://docs.digitalocean.com/reference/doctl/reference/compute/droplet/delete/) only by the returned numeric ID after matching the VPC and name. It then checks that the Droplet has disappeared.

## Interrupted cleanup

Keep the provider home, Terraform state, current credentials and the original run ID until cleanup is confirmed. On interruption check the original journal. Replace `RUN_ID` below with its full generated name.

```sh
python3 -m roplu.providers --home "$state" show RUN_ID
python3 -m roplu.providers --home "$state" cleanup RUN_ID
```

A missing create response, unresolved resource ID, changed state or failed readback can require manual reconciliation. Inspect the original account, region, exact ID, unique run name, disks, NICs and charges before authorizing any further action. Do not force-delete by a name prefix, reuse an old workspace or discard the original journal. A timeout does not establish that a remote operation stopped. VM billing can continue until actual deletion.

## Test without cloud credentials

Run `PYTHONPATH=src:tests python3 -B -m unittest test_provider_hosts`. With a trusted local Docker engine and cached image add `ROPLU_DOCKER=1` for a real container and simulated lost reply. Run the [Terraform mock suite](../deployment/cloud/README.md) for the pinned providers and both sets of plans. No cloud account is required for these checks.


For a real Terraform CLI recovery exercise, set `ROPLU_TF_LOCAL_MIRROR` to a trusted, local Terraform filesystem mirror containing `registry.terraform.io/hashicorp/local` version 2.6.1. The fixture installs only this pinned provider from that mirror. It uses an ordinary disposable file instead of a VM, interrupts the client immediately after the create and delete commands, then confirms the original ID disappeared using the refresh-only readback. No cloud or SSH connection is made by this fixture.
