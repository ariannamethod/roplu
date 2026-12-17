# Provider integration matrix

This matrix explains worker types and inventory. For 0.2.0 execution modes, live results and recovery steps see the [operator guide](providers.md).

The inventory lists Hugging Face Spaces, Deno Deploy applications and Vercel projects.
Execution uses [Hugging Face Jobs](provider-apps.md), [Deno Sandbox or Vercel Sandbox](provider-sandboxes.md),
each with separate access requirements.

**Use the [inventory collector](collect-inventory.md) for the full list of 33 entries.**
The console distinguishes observed resources from verified [paired hosts](peers.md).
A controller can run a [local example](demo.md) or request one approved test
on a paired Docker host over SSH. Each worker keeps its own SQLite state.
A real Linux AMD64 NAS ran a test and reproduced lost-reply recovery.
The [Debian AMD64 guest](vm.md) ran separately under QEMU using serial transport.
See the [readiness matrix](readiness.md) for the limits of each trial.

The [optional Terraform recipes](../deployment/cloud/README.md) describe
a single private VM on [AWS](../deployment/cloud/aws-private-host/README.md),
[Google Cloud](../deployment/cloud/gcp-private-host/README.md),
[Azure](../deployment/cloud/azure-private-host/README.md) or
[Oracle Cloud](../deployment/cloud/oci-private-host/README.md).
The Terraform tests cover schemas and mocked plans. Separate short-lived AWS, Google and Oracle VMs exercised the registry with no Docker workload. Creation defaults to
off. When enabled, each root produces a drained inventory for
[local review](fleet.md). No recipe enrolls a remote host or schedules work.

The vendor links below describe capabilities to evaluate. Cloud Docker dispatch remains **experimental**. Check availability, costs and permissions for
your own environment before creating resources.

## Start with a machine you control

Use the [Terraform or OpenTofu examples](../deployment/terraform/README.md)
to describe **existing hosts only**. The module produces `roplu.fleet.v1`
inventory for the `local-docker` backend and `node-test` profile. It creates
no infrastructure. For multiple hosts, select one manifest per machine.
Each controller keeps its own database, Docker Engine and capacity limit.

On the intended host, set `CLI` to this checkout's installed executable,
`STATE` to the absolute path of its initialized state directory and
`MANIFEST` to the selected JSON file. Review the plan before changing any
inventory. Older installations may lack `fleet`. Check `"$CLI" --help` first.

```sh
(
  set -eu
  test -s "$STATE/state.sqlite3"
  "$CLI" --home "$STATE" doctor
  "$CLI" --home "$STATE" --json fleet plan "$MANIFEST"
  "$CLI" --home "$STATE" --json advice
)
```

`advice` describes the current inventory. A plan adds no eligible slots.
Keep the [operator dashboard](operator-access.md) on loopback. Run the
controller on the machine that owns the engine and its persistent local
disk. Do not share the live database between machines.

| Existing machine | Fit | Required check on that machine |
| --- | --- | --- |
| Linux server or NAS | A paired host uses a local Docker Unix socket. A Linux NAS passed receipt recovery. | Check the pinned image, worker limits, local file locking and recovery after a controlled restart. A mounted network share alone cannot supply this environment. |
| [Amazon EC2](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/concepts.html), [Google Compute Engine](https://docs.cloud.google.com/compute/docs/instances), [Azure Virtual Machines](https://learn.microsoft.com/en-us/azure/virtual-machines/overview), [DigitalOcean Droplets](https://docs.digitalocean.com/products/droplets/) | An existing Linux VM can be evaluated as an independent Docker host. | Confirm the actual CPU architecture, engine identity and local state survive the intended stop/start cycle. Keep the original disk during recovery. |
| [Oracle Cloud Infrastructure Compute](https://docs.oracle.com/en-us/iaas/Content/Compute/Concepts/computeoverview.htm) | [Ampere A1](https://docs.oracle.com/en-us/iaas/Content/Compute/References/computeshapes.htm) is an Arm VM candidate. | Verify a native Linux ARM64 worker, resource limits and a restart with a held attempt. No capacity or free-tier quota is assumed. |

## Jobs and CI

A job that starts as soon as it is submitted needs a different execution
contract. [Backend v1](extensions.md) requires a stopped container, a
separate start, repeatable inspection and proof of removal. Never fabricate
a Docker ID or map an accepted submission to a completed test.

| Candidate | Workload fit | Required integration test |
| --- | --- | --- |
| [Amazon ECS standalone task](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/standalone-tasks.html) | One container task per attempt. | Recover the original task after a lost submission response. Check its exit code and verify that no duplicate ran. |
| [AWS Lambda](https://docs.aws.amazon.com/lambda/latest/dg/images-create.html) | An event handler with a Lambda-compatible runtime interface. The standard Roplu worker image has a different entrypoint. | Test [asynchronous redelivery](https://docs.aws.amazon.com/lambda/latest/dg/invocation-async-error-handling.html), timeout and a lost response. Require one durable result for the original attempt. |
| [Google Cloud Run Jobs](https://docs.cloud.google.com/run/docs/create-jobs) | One execution with one task. A [Cloud Run service](https://docs.cloud.google.com/run/docs/overview/what-is-cloud-run) handles requests separately. | Set [task retries](https://docs.cloud.google.com/run/docs/configuring/max-retries) to zero for the first test. Track the execution independently of the reusable job definition. Verify cancellation and terminal evidence. |
| [Azure Container Apps Jobs](https://learn.microsoft.com/en-us/azure/container-apps/jobs) | Finite manual, scheduled or event-triggered executions. | Start with a manual job. Match the execution and every replica to the attempt, including failed or retried replicas. |
| [GitHub Actions](https://docs.github.com/en/actions/concepts/runners/github-hosted-runners) | CI can run tests and retain a report. A [self-hosted runner](https://docs.github.com/en/actions/concepts/runners/self-hosted-runners) can use an independently qualified local host. | Restrict the runner to trusted work. Cancel a workflow after submission and recover the attempt on the original host. Check which evidence survives runner disposal. |

## Managed services and edge runtimes

| Candidate | Useful role | Required integration test |
| --- | --- | --- |
| [Render background workers](https://render.com/docs/background-workers) and [one-off jobs](https://render.com/docs/one-off-jobs) | A queue consumer or a bounded job based on an existing service. | Restart the consumer mid-task. For a one-off job, retain evidence independently of the base service's disk. |
| [PythonAnywhere scheduled tasks](https://help.pythonanywhere.com/pages/ScheduledTasks/) and [always-on tasks](https://help.pythonanywhere.com/pages/AlwaysOnTasks/) | A Python reporting process where the plan permits it. | Read an exported fixture twice, interrupt the process and confirm it resumes without double counting. No Docker access is assumed. |
| [Koyeb workers](https://www.koyeb.com/docs/reference/services), [Northflank services](https://northflank.com/docs/v1/application/run/run-an-image-from-a-container-registry) and [Railway services](https://docs.railway.com/services) | A separately packaged consumer. [Northflank jobs](https://northflank.com/docs/v1/application/run/run-an-image-once-or-on-a-schedule) also offer finite runs. | Replace a replica during a task. Fence the old owner and verify that only one result can release the reservation. |
| [Hugging Face Docker Spaces](https://huggingface.co/docs/hub/spaces-sdks-docker) | A containerized demonstration with synthetic records. | Rebuild and restart it. Confirm the demonstration still works with an empty writable filesystem. |
| [Fly Machines](https://docs.fly.io/machines/overview) and [Cloudflare Containers](https://developers.cloudflare.com/containers/) | Provider-managed execution environments with their own lifecycle. | Test start, termination and cleanup by provider instance ID. Verify storage and identity across replacement. |
| [Cloudflare Pages](https://developers.cloudflare.com/pages/framework-guides/deploy-anything/) | Publish static guides or a sample report viewer. [Pages Functions](https://developers.cloudflare.com/pages/functions/) use Workers. | Inspect the published assets for private state. Confirm a selected local record never leaves the browser. |
| [Cloudflare Workers](https://developers.cloudflare.com/workers/runtime-apis/nodejs/), [Deno Deploy](https://docs.deno.com/deploy/reference/runtime/), [Vercel Functions](https://vercel.com/docs/functions), [Netlify Functions](https://docs.netlify.com/build/functions/overview/) and [Azure Functions](https://learn.microsoft.com/en-us/azure/azure-functions/functions-overview) | A read-only catalog or an event handler. Node API compatibility alone cannot qualify a Docker execution host. | Test cold starts, repeated requests and interrupted responses. Verify that a read-only route cannot submit work or reach a controller. |

[Defang](https://docs.defang.io/docs/intro) deploys Compose applications
to a selected cloud. Count the underlying compute once. Before adopting a
deployment recipe, inspect the generated resources and cost, verify the
chosen runtime against the matching row above and test teardown independently.

## Evidence required for execution support

1. **Bind one attempt.** Record the input digest, runtime version, limits,
   original provider resource ID and attempt ID. Reject a second launch on
   the same reservation and an observation from a different resource.
2. **Exercise both outcomes.** Run a passing and a deliberately failing
   fixture. Verify the saved artifact bytes and show the test outcome
   separately from the reservation phase.
3. **Interrupt the controller.** Lose a reply during launch, then restore
   access and inspect the original work without replay. Exercise timeout,
   cancellation and a failed cleanup. Missing evidence must retain the hold.
4. **Verify release.** For Docker, prove container absence on the original
   engine. For a new runtime, specify and test equivalent terminal and
   cleanup evidence before enabling release. Test proven non-execution
   separately using the [withdrawal rules](operations.md).
5. **Publish a reproducible test report.** Include versions, platform,
   checks run and skipped, remaining resources and known limits in the
   [readiness matrix](readiness.md). Use synthetic inputs and exclude
   secrets, private identifiers and raw logs.

The [record tests](../tests/test_records.py) and
[recovery tests](../tests/test_recovery.py) define a starting point.
A simulated provider can exercise failure handling. Qualifying a target
also requires a recorded run on that target.
