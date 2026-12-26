# One run, one recovery record

**0.2.0 · Experimental operator CLI.** Bernstein assigns each stage of a Yople workflow. Roplu runs a reviewed file for that stage, checks cleanup and returns evidence for the next agent. After a lost connection, use the same operation key. Check the outcome and resource cleanup separately before accepting the evidence.

This operator CLI requires a reviewed checkout. The offline installer does not configure cloud accounts. The dashboard, catalog API and MCP cannot start cloud operations. Inventory grants no execution rights. No remote scheduler is enabled. Run trusted, non-sensitive tests only. Arbitrary agents, unattended fleet scaling and production failover are outside this experiment.

## Try the local path

Use a trusted POSIX account with Python 3.12+, a local Docker Unix socket and the [pinned Node image](install.md#run-the-included-test) already cached. Run from the checkout root. Keep the same private state directory throughout recovery.

```sh
umask 077
export PYTHONPATH=src
python3 -m roplu.providers catalog
python3 -m roplu.providers plan local --config examples/providers/local.json \
  --test examples/providers/sum.test.cjs --key trial01
```

Expect a plan with a local Docker execution profile and hashes of your configuration and test. Review the actual file, target account, declared execution scope, cost and removal path. Set `REVIEWED_DIGEST` to the exact approved value from `approve`. The digest protects against input drift. Authority to spend or send the file must come from the operator.

```sh
python3 -m roplu.providers run local --config examples/providers/local.json \
  --test examples/providers/sum.test.cjs --key trial01 --approve "$REVIEWED_DIGEST"
```

Save the `roplu-…` name printed at startup. Expect `passed`, `closed` and `cleanup=confirmed`. A receipt always leaves `approved=false` for independent review. Repeat the exact command with the same key to retrieve that run without dispatching again. Use a new key only for a separately approved new operation.

## What actually runs

The [inventory collector](collect-inventory.md) accepts exports for 33 entries.
It also has direct reads for 31. Deno and Replit inventory use exports only.
Inventory and execution have different requirements.

Provider and product names identify the services a target uses. They belong to their owners. Roplu is independent and is not affiliated with or endorsed by any of them. You use each service under its own terms.

| Execution path | Entries | What the operator supplies |
| --- | ---: | --- |
| Provider operation | 25 | Your own account, authority to create or dispatch one workload, and any required network, app, role or binding. Some adapters invoke existing services. |
| Existing host or app | 3 | A NAS, Debian host or Replit development app that you control. |
| Local only | 5 | Docker, a local Prefect flow, Compose for Defang, a Pages handler or a Netlify function. |

Count each entry once. Cloudflare Workers has both a local harness and a hosted
Workflow path and counts in the provider row. The 33 entries expose 40 catalog
choices across all modes. Each choice pairs one service with one mode.

**Evidence by entry.** Three cloud VM entries and one existing NAS have live
execution evidence. Eight entries have local or component checks, including
the Debian guest under QEMU. The other 21 have provider contract tests.
Look up the specific route below before using a real account.

Each row is an inventory entry. Some entries share providers. **Live VM** covers a specific mode exercised on a new machine with resource readback. The in-guest drill used ephemeral IPv4 on all three platforms. **Live host** covers an existing host. **Local** identifies which runtime or component was exercised. **Contract** means tests with simulated provider responses, even when the actual guest command also ran locally. Those rows require live qualification. [Local process tests](provider-cli-checks.md) also cover Azure Jobs, Deno, Railway and Vercel. The catalog's `evidence` describes a specific path, never blanket support for all modes of a provider.

| Key | What Roplu provisions or uses | Evidence |
| --- | --- | --- |
| `local` | One Docker worker slot and container | Local Docker on Apple silicon |
| `nas` | [Temporary SSH worker](provider-hosts.md) and Docker on an existing machine | Live host, Linux x86-64 |
| `debian` | [Existing SSH peer or temporary worker](provider-hosts.md) | Debian AMD64 under QEMU with real Docker and lost-reply recovery. OpenSSH reached a local bridge with serial transport to the guest. Direct guest SSH remains unverified |
| `aws-ec2` | Amazon EC2 Debian VM or [Terraform and SSH](provider-hosts.md) | Live VM in isolated Python and guest-agent modes. Terraform path has contract tests |
| `aws-ecs` | [Amazon ECS task on Fargate](provider-cloud.md) using a private cluster and task definition | Contract |
| `aws-lambda` | [Temporary function](provider-cloud.md) using a dedicated role | Contract |
| `gcp-compute` | Debian VM or [Terraform and SSH](provider-hosts.md) | Live VM in isolated Python and guest-agent modes. Terraform path has contract tests |
| `gcp-run` | [Cloud Run job](provider-cloud.md) | Contract |
| `gcp-services` | [Private Cloud Run service](provider-cloud.md) | Contract |
| `azure-vm` | [Terraform VM and SSH](provider-hosts.md) | Contract |
| `azure-jobs` | [Container Apps job](provider-cloud.md) on an existing environment | Contract |
| `azure-functions` | [Temporary handler](provider-cloud.md) in an existing private app | Contract |
| `oci` | Ubuntu VM or [Terraform and SSH](provider-hosts.md) | Live VM in isolated Python and guest-agent modes. Terraform path has contract tests |
| `digitalocean` | [Private Droplet](provider-hosts.md) on an existing VPC | Contract |
| `github-codespaces` | [Temporary Codespace](provider-github.md) for an immutable revision | Contract |
| `replit` | [Temporary SSH job](provider-replit.md) on an existing development App | Contract |
| `github-actions` | [Dispatch and track](provider-github.md) an existing private workflow | Contract |
| `pythonanywhere` | [Scheduled task](provider-apps.md) | Contract |
| `pythonanywhere-always` | [Always-on task](provider-apps.md) with a single-use guard | Contract |
| `render` | [One-off job](provider-apps.md) attached to a service | Contract |
| `koyeb` | [Sandbox](provider-apps.md) in an existing app | Contract |
| `northflank` | [Manual job](provider-apps.md) and one execution | Contract |
| `railway` | [Temporary sandbox](provider-apps.md) | Contract |
| `huggingface` | [Hugging Face Jobs](provider-apps.md) CPU job with separate access from Spaces | Contract |
| `fly` | [Machine](provider-apps.md) in an existing app | Contract |
| `cf-containers` | [Container instance](provider-cfcontainer.md) through an existing private binding | Local workerd, Durable Object RPC and SQLite. Container simulated |
| `cf-workers` | Local Worker or temporary private Workflow | Local workerd. Hosted Workflow has contract tests |
| `cf-pages` | Pages `onRequest` handler in a local harness | Local workerd only |
| `deno` | [Deno Sandbox](provider-sandboxes.md) | Contract |
| `vercel` | [Vercel Sandbox](provider-sandboxes.md) | Contract |
| `netlify` | [Web handler build and invocation](provider-netlify.md) | Local esbuild and Node only |
| `defang` | One-off service using the Compose convention | Local Docker Compose only |
| `prefect` | Ephemeral flow with one Docker slot | Local Prefect and Docker only |

## In-guest recovery agent

The [guest-agent guide](guest-agent.md) covers a separate, opt-in exercise on Amazon EC2, GCE and OCI. Each VM downloads pinned public files via HTTPS and runs a small local language model with a fixed tool menu. This mode changes network and compute costs. Existing isolated jobs retain their original network settings and never fetch these files.

## Carry results between clouds

Read the [cross-cloud handoff guide](cloud-handoffs.md) before enabling guest JSON. The normal VM path sends an exit marker only. With explicit opt-in, the provider console also receives the bounded output. The source and result must both be safe for provider retention.

## Execution profiles

From the checkout root, inspect the defaults offline. The command reads the packaged [profile catalog](../src/roplu/provisioning/profiles-v1.toml). It requires no cloud account and creates no resources.

```sh
PYTHONPATH=src python3 -m roplu.providers profiles
```

**Choose an image.** Supply the exact regional `image` in your private JSON. The release sets the supported OS family, image source checks, architecture, disk and default machine for each mode. The AWS driver checks the AMI owner and name with EC2 before it creates a network. The Google driver uses the specified Debian image project. The Oracle driver selects an available platform image with the exact name and OS for the shape.

**Adjust one run.** For `isolated-python` or `guest-agent`, add the optional `vm` object to the JSON. Leave it out to use the defaults. This complete example uses placeholders suitable for an **offline plan only**. Use a new key and replace the account and image before considering a run.

```json
{
  "mode": "isolated-python",
  "account": "123456789012",
  "region": "us-east-1",
  "image": "ami-11111111111111111",
  "vm": {
    "availability_zone": "us-east-1b",
    "network_cidr": "172.19.33.0/24",
    "subnet_cidr": "172.19.33.64/28",
    "machine": "t3.small"
  }
}
```

| Option in `vm` | Where it applies | What to check |
| --- | --- | --- |
| `subnet_cidr` | All three VM providers | A private IPv4 `/28` at a network boundary. Choose an unused range. |
| `network_cidr` | AWS and OCI | A private IPv4 `/24` containing the subnet. Change both together when moving the network. |
| `availability_zone` | AWS | Use the configured region plus one lowercase zone letter. Google uses the top-level `zone`. |
| `machine` | `isolated-python` only | Select `python_machine` or `guest_machine` by its exact value in the provider profile. Larger machines may cost more. Guest agents always use their reviewed size. |

**Check what will run.** Use the [plan command](#run-an-isolated-python-vm) and read `vm` in its output. For AWS Lambda, Azure Container Apps Jobs, Fly, Hugging Face Jobs and the local Defang rehearsal, read `service` for the resource or runtime settings. Each section includes a version and a digest of the selected defaults. The approval also covers the effective settings, input and private JSON. Check the account, location and cost separately.

**If planning stops**, remove unrecognized keys and check the image prefix, zone and network boundaries. Use `10.0.0.0/8`, `172.16.0.0/12` or `192.168.0.0/16` for private addressing. Never edit an installed profile to force a match. A different image family or guest runtime needs a reviewed release. [Node image pins](../src/roplu/state/worker.toml) are separate from controller preferences and cannot be overridden by the job.

**After an upgrade**, generate a fresh plan before launching a new job. If you already submitted the job, [inspect the original run](#resume-after-a-disconnect) using its retained home and ID. Cleanup uses the saved journal, including journals that predate these profiles.

## Run an isolated Python VM

Use an approved disposable account or dedicated project with no shared writers. Check prices, quotas, regional availability and deletion rights first. Use the provider's native authenticated client. Keep secrets out of the JSON. Each plan accepts one trusted UTF-8 Python file up to 9,000 bytes with a 90–600 second observation timeout. The guest runs an isolated Python process as an unprivileged user with a short deadline. The input travels through instance metadata and may be retained by the provider. Use a synthetic file such as [the stale receipt test](../examples/providers/check_receipt.py).

| Provider | Required JSON fields | Required image and client |
| --- | --- | --- |
| AWS | `mode`, `account`, `region`, `image` | AWS CLI, Debian 13 AMD64 AMI from the configured Debian publisher in the requested region, zone a and t3.micro by default |
| Google | `mode`, `project`, `zone`, `image` | gcloud, dated `debian-13-trixie-vYYYYMMDD` image, e2-micro by default. Use a project without shared startup metadata |
| Oracle | `mode`, `tenancy`, `region`, `image` | Optional `oci==2.155.1` in the operator environment, platform Canonical Ubuntu 24.04 image name, VM.Standard.E2.1.Micro and matching SDK profile |

Set `mode` to `isolated-python`. Substitute your reviewed identifiers in a private JSON file outside the repository. This example plans one machine. Only the separately approved `run` command creates resources.

```sh
python3 -m roplu.providers plan aws-ec2 --config "$HOME/private/aws.json" \
  --test examples/providers/check_receipt.py --timeout 260 --key slot-check-01
```

The adapter creates an isolated network and one machine without a public IP. It checks a serial marker bound to the run and test digest, then removes compute and checks disks and network resources. AWS uses delayed guest shutdown as a fallback. GCE requests automatic VM deletion after 300 seconds. OCI requires operator cleanup if the controller disappears. Always reconcile from the original state directory. A serial marker is an observation from a trusted guest, without signed hardware attestation. This path tested a Python workload, without installing the full Roplu service in each cloud.

## Other local runtimes

Use the same plan and run pattern with a separate key for each exercise.

* **Workers, Pages and Netlify.** Use Node 26.10.0 and `npm ci --prefix deployment/provider-edge --ignore-scripts --no-audit --no-fund`. Choose `cf-workers`, `cf-pages` or `netlify` with `examples/providers/edge-local.json` and `examples/providers/check-slot.js`. The handler returns the matching run ID. Workers and Pages use Miniflare. The Netlify-style function runs from a local esbuild bundle in Node. This check skips Netlify tooling and deployment. The operator must trust the module. The local Node process can use the host filesystem. See [Pages local development](https://developers.cloudflare.com/pages/functions/local-development/) and [Netlify constraints](provider-netlify.md).
* **Private Worker Workflow.** Only `cf-workers` supports the experimental remote mode. It requires `{"runtime":"workflow","account":"<32 lowercase hex digits>"}` and the native `CLOUDFLARE_API_TOKEN` environment variable. Confirm billing, disabled public previews and deletion permissions in a dedicated account first. The driver uploads a temporary Worker and Workflow, checks an instance's output and attempts removal of all three. Hosted execution remains unverified.
* **Defang rehearsal.** Use `defang` with `examples/providers/compose-local.json` and `examples/providers/sum.test.cjs`. The adapter creates a Compose project with one [one-off service](https://docs.defang.io/docs/concepts/one-off-jobs) configured with `restart: "no"`. It verifies the exact container ID and project labels, starts the test, checks the exit status, removes the container and verifies local resources are absent. The local manifest targets Docker only. Hosted stacks require separate billing, exposure and teardown controls.
* **Prefect.** Install `prefect==3.4.9` and `fastapi==0.115.14` in a separate environment. Use a fresh private `PREFECT_HOME`, set `PREFECT_SERVER_ANALYTICS_ENABLED=false` and leave cloud API URL and key unset. Choose `prefect` with the same files as `local`. The harness stops its ephemeral server after the run.

Optional SDKs, Node dependencies, Terraform providers and cloud images are separate operator prerequisites. They are outside the core wheel and require their own review before distribution.

## Resume after a disconnect

```sh
python3 -m roplu.providers show "$RUN_ID"
python3 -m roplu.providers cleanup "$RUN_ID"
python3 -m roplu.providers show "$RUN_ID"
```

* **Passed and confirmed** permits an evidence review. The next step is [independent acceptance](ecosystem.md#provider-receipts).
* **Failed or unknown and confirmed** means the resources were retired. An unobserved guest result stays unknown. A successful cleanup command only certifies the adapter's cleanup condition.
* **Unconfirmed or hold** means verify the account, original resource IDs and remaining provider objects. Keep the private home, lock and credential access intact. Retry cleanup on this run only. A lost create reply, stale identity or a provider outage may require a human to account for the resource. Keep monitoring charges during recovery.

If Amazon EC2, Google Compute Engine or Oracle refuses the VM, for example for lack of capacity, cleanup removes the network made for it and confirms the run. These providers keep a subnet that still holds a machine, so its removal proves that no VM was left. A VM that is listed late is removed first. Repeat `cleanup` to close a run that Roplu 0.3.2 or earlier left on hold for this reason. Cleanup has no such proof for the first network or a gateway, so a refusal there can still leave the run on hold.

The local single-use key is scoped to provider and state directory. Copying the directory, losing it, changing keys or provider retries can defeat deduplication. The timeout bounds individual operations and guest execution. It cannot cap total charges. Run journals, workload copies, provider logs and audit records can survive cleanup. The receipts bind local observations and hashes. Protect the original evidence against modification and keep an independent trusted record for review.
