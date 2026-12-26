<a href="https://www.roplu.com/">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/sipyourdrink-ltd/roplu/main/docs/brand/readme-dark.svg">
    <img src="https://raw.githubusercontent.com/sipyourdrink-ltd/roplu/main/docs/brand/readme-light.svg" width="256" alt="Roplu">
  </picture>
</a>

# Self-hosted infrastructure for AI agents

[Website](https://www.roplu.com/) · [Install](#install-from-pypi) · [PyPI](https://pypi.org/project/roplu/) · [Offline kit](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/kit.md) · [Infrastructure](https://www.roplu.com/infrastructure/) · [Interactive cloud drill](https://demo.roplu.com/#cloud-drill) · [Docs](https://www.roplu.com/docs/) · [Module map](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/modules.md)

Choose where an agent's work runs. Roplu can use a Docker host you control,
attach to a trusted worker or provision a temporary VM for an approved task.
The controller records the outcome and checks cleanup separately.

If you use Claude Code, [connect the read-only catalog](https://www.roplu.com/connect/)
for setup and recovery instructions. [Load the plugin](https://www.roplu.com/connect/#claude-plugin)
to use `/roplu:setup` or `/roplu:recover`. You run the commands. The catalog
cannot inspect your machines or start a job.

## Install from PyPI

The published controller is available as [`roplu` on PyPI](https://pypi.org/project/roplu/0.4.0/).
Use Python 3.12 or newer on macOS or Linux. From a new directory, create an
isolated environment and install the released version:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install "roplu==0.4.0"
.venv/bin/roplu version
```

The package includes the controller CLI, local dashboard and worker script.
Running the local worker also requires Docker and the
[pinned image](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/install.md#run-the-included-test). Provider provisioning
helpers require the [full reviewed source checkout](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/providers.md).

Use the [0.4.0 documentation](https://github.com/sipyourdrink-ltd/roplu/tree/v0.4.0/docs)
for this package. For offline installation, download the verified
[kit from GitHub Releases](https://github.com/sipyourdrink-ltd/roplu/releases/tag/v0.4.0).
The [Quick start](#quick-start) below builds the current source checkout.

## Plan, run and verify

1. **Plan.** [Inspect your inventory](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/collect-inventory.md). Choose a
   target, review the workload, permissions and cost, then approve the exact
   [provider plan](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/providers.md). [Inspect VM and service defaults](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/providers.md#execution-profiles) offline.
2. **Run.** Use your own account or an existing machine. The experimental
   operator CLI can start a job, create a temporary resource or run a local
   check, depending on the adapter. A local simulation exercises only the
   components named in the [coverage table](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/providers.md#what-actually-runs).
3. **Verify.** Keep the original operation key. Check the result and the
   cleanup receipt before handing work to the next agent. The provider may
   retain records after a job ends.

**33 inventory entries.** Of these, 25 have a provider-side operation,
3 use an existing host or app and 5 run locally only. These are distinct
targets, including multiple services from the same provider. Live trials
covered temporary VMs on AWS, Google Cloud and Oracle Cloud, plus an
[existing Linux NAS over SSH](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/provider-hosts.md).

**Lost the reply?** Inspect the original attempt before submitting anything
again. In a local Docker trial the submitting process stopped while the
worker was running. The container exited with code `0`, but Roplu could
no longer confirm that the worker received the full test. The result
stayed `UNKNOWN`. After verifying cleanup, Roplu released the slot.
The test was submitted once. The worker now also leaves
[its own result](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/operations.md#what-an-exit-code-proves) in the
container's log, so reconciliation can settle such a case.

## What changed in 0.2.0

[Run a recovery drill across three clouds](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/guest-agent.md) with Bernstein
and a Yople workflow. On each temporary VM a small CPU model picks one of
two tools at a time. Roplu checks each result and verifies teardown before
the next handoff. In the recorded exercise AWS took a snapshot, Google Cloud
rejected a damaged copy and restored a verified backup. Oracle Cloud
matched **22 of 22** synthetic records. Two unknown outcomes stayed unknown.

The drill runs a fixed recovery workflow with synthetic data. It requires
a reviewed source checkout, cloud accounts, explicit approval for each
operation and temporary downloads. The guest profile accepts only the
three defined stages and their fixed tool menus.
Start with the [local demo](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/demo.md) for a test without a cloud account.

**Single trusted operator.** The default Docker worker runs small, self-contained
Node.js tests. The reference setup uses macOS on Apple silicon and Docker
Desktop with Linux ARM64 containers. The [Debian AMD64 profile](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/vm.md)
was exercised under QEMU. See the [readiness matrix](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/readiness.md) for
platform details and limitations.

Already running a test? Open the [console](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/console.md), choose **Fleet → Peer jobs**
and copy the recovery command for the original operation. For a test submitted
on the local controller, use **Recovery** instead.

## Quick start

For [packaged releases](https://github.com/sipyourdrink-ltd/roplu/releases),
download the verified files from GitHub and check the digest. The commands
below build and install the version in your checkout.

Use one trusted POSIX shell in the checkout root on local disk. Install
Python 3.12+ as `python3` with SQLite, uv 0.14.0 and the Docker CLI. Select a local
Docker Engine over a Unix socket and [cache the pinned Node image](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/install.md#run-the-included-test).
Roplu never pulls images automatically.

For a fully offline installation use the [verified kit](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/kit.md).
The source build below uses the network for uncached build dependencies. Keep the printed directory for
recovery. Stop if a command fails.

```sh
set -eu
umask 077
mkdir -p "$PWD/.roplu"
root=$(mktemp -d "$PWD/.roplu/quickstart.XXXXXXXX")
printf 'Controller and state in %s\n' "$root"
uv build --wheel --python python3 --out-dir "$root"
uv venv --offline --python python3 "$root/controller"
py="$root/controller/bin/python"
wheel="$root/roplu-$(uv version --short)-py3-none-any.whl"
uv pip install --offline --python "$py" "$wheel"
roplu_demo() { "$root/controller/bin/roplu" --home "$root/state" "$@"; }
roplu_demo doctor
```

Register one slot and run the [capacity tests](https://github.com/sipyourdrink-ltd/roplu/blob/main/examples/workload/capacity.test.cjs).
They count two free slots in a mixed inventory and zero in an empty one.

```sh
roplu_demo register local worker slot
roplu_demo heartbeat worker
roplu_demo --json run slot examples/workload --task test-capacity > "$root/run.json"
id=$("$py" -I -c 'import json, sys; print(json.load(sys.stdin)["id"])' < "$root/run.json")
roplu_demo --json attempt "$id"
roplu_demo artifact "$id"
roplu_demo status
```

Expect one free slot. The [full walkthrough](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/demo.md) also checks the
event history and the SHA-256 digest of the stored result.

## Local operator commands

| Task | Command | What it verifies |
| --- | --- | --- |
| Find a first-run prerequisite failure | [`roplu --json doctor`](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/doctor.md) | Docker CLI, local endpoint, engine and pinned image. A prerequisite check does not establish slot eligibility or a workload result. |
| Use an available slot from a reviewed list | [`roplu run-any examples/workload --resource slot-a --resource slot-b --task test-capacity`](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/run-any.md) | The first eligible candidate is reserved atomically. There is no retry on another slot after reservation. |
| Report an existing attempt to CI | [`roplu junit-report ATTEMPT > result.xml`](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/ci-reports.md) | One verified execution summary. Only verified success with completed cleanup returns exit status zero. |

Use `--home` to select the same controller state for the run and its report.
The [CI guide](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/ci-reports.md) includes GitLab and Jenkins examples for
trusted runners. Reporting does not execute or reconcile a workload.

## Read the execution record

Check **both** the test outcome and the reservation phase. In this abbreviated
synthetic record, `SUCCEEDED` means the tests passed and `RELEASED` means
Roplu verified cleanup. A failing test can also release its slot.

```json
{
  "schema": "roplu.execution.v1",
  "attempt": {
    "task_id": "test-capacity",
    "resource_id": "slot",
    "outcome": "SUCCEEDED",
    "exit_code": 0,
    "phase": "RELEASED",
    "cleanup": {"absent": true}
  },
  "artifact": {"verified": true},
  "release": {"released": true}
}
```

The [full record](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/execution-v1.schema.json) includes the attempt ID,
input revision, image, events and digests. Digests check consistency.
They do not authenticate the producer. Roplu discards raw test output.

## How a slot moves through the system

```mermaid
flowchart LR
    Files[Local .cjs snapshot] --> CLI[Operator CLI]
    CLI <-->|Reservation and evidence| DB[(Local SQLite)]
    CLI <-->|Unix socket| Engine[Docker Engine]
    Engine --> Worker[Short-lived Node container]
    DB --> API[Read-only loopback API]
    API --> Dashboard[Dashboard]
```

1. **Reserve.** A free slot is unoccupied. `roplu_demo advice` also checks
   recorded worker health, heartbeat age, backend and drain status. Submission
   checks Docker and rejects duplicate outstanding work for the same task
   and input, even on another slot.
2. **Run.** The worker receives up to 32 top-level `.cjs` files (256 KiB
   encoded) over stdin and runs `node --test` without dependency installation,
   external networking or host mounts.
3. **Release or hold.** Roplu checks the container's exit, saves the result
   and confirms removal. If evidence is missing, the slot stays reserved.
   After an interruption, run `roplu_demo pending`, restore access to the
   same engine and run `roplu_demo reconcile ID` with the reported attempt ID.
   Reconciliation never replays tests. For an abandoned reservation, use
   `roplu_demo withdraw ID` after [reviewing the evidence](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/operations.md#withdraw-an-unstarted-attempt).
   Missing proof can still block release. There is no force-release command.

See the [architecture decision](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/architecture.md) and
[operations guide](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/operations.md) for recovery and maintenance.
The operator sends heartbeats and initiates recovery manually.

## Inspect a run

Use `roplu_demo attempts` and `roplu_demo events` for history. On a trusted
host, run `roplu_demo serve --port 0` and open the printed loopback URL.
The read-only dashboard polls the local API for capacity, holds, attempts
and artifacts. Stop it with **Ctrl+C**.

**Trust boundary.** Use one trusted operator and reviewed workloads only.
Protect Docker access and the private state directory. Any process that can
reach the unauthenticated listener can read the records and artifacts.
Keep the server off shared hosts, proxies and tunnels. See [Security](https://github.com/sipyourdrink-ltd/roplu/blob/main/SECURITY.md).

## Workers and integrations

- [Pair a trusted host](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/peers.md) over SSH. Recover the same task after
  a dropped reply, check the receipt and revoke the pairing when finished.
- [Inspect 33 platform entries](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/collect-inventory.md). An exported
  project or cloud resource does not add an execution slot.
- [Schedule a reviewed check](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/integrations.md), verify a batch result
  or serve a minimal receipt through a read-only edge adapter.

- [Review a local worker inventory](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/fleet.md) with a digest-bound plan.
  Choose a [Terraform or OpenTofu template](https://github.com/sipyourdrink-ltd/roplu/blob/main/deployment/terraform/README.md)
  for machines you own or inspect [private VM examples for AWS, GCP, Azure and OCI](https://github.com/sipyourdrink-ltd/roplu/blob/main/deployment/cloud/README.md).
  The [provider matrix](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/provider-matrix.md) separates existing hosts,
  jobs, services and edge deployments.
- [Connect Yople, Org Kit, Bernstein, Roplu and Role Pack](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/ecosystem.md)
  to carry one reviewed test from the workflow to its report.

- [Python extensions](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/extensions.md) implement Backend v1 or Exporter v1.
  Each worker uses its own local Docker Engine.
- [Bernstein](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/bernstein.md) handles task orchestration and governance.
  Roplu's offline adapter prepares reports and compares receipts. The
  offline checks used Bernstein 4.0.4, 4.0.0 and 3.20.0 with synthetic tasks.
  For 4.0.4 use the [source adapter](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/bernstein.md). The v0.2.0 kit supports 4.0.0 and 3.20.0. The separate
  [recovery drill helper](https://github.com/sipyourdrink-ltd/roplu/blob/main/tools/guest_drill.py) writes to an isolated
  Bernstein board. The operator runs the provider commands.
- Yople covers workflows, roles, procedures and knowledge. Hireex and
  Patefona are independent applications. None is required to run Roplu.

## Projects we recommend

<!-- PyPI ignores the theme markers. Its class "hidden" removes the dark copies there. GitHub drops the class. -->
<p>
  <a href="https://trace.agentrust-io.com/#gh-light-mode-only"><img alt="Roplu recommends TRACE" src="https://raw.githubusercontent.com/sipyourdrink-ltd/roplu/main/docs/brand/recommendations/roplu-recommends-trace-light.svg?v=editorial-2#gh-light-mode-only" height="20"></a><a href="https://trace.agentrust-io.com/#gh-dark-mode-only"><img alt="Roplu recommends TRACE" src="https://raw.githubusercontent.com/sipyourdrink-ltd/roplu/main/docs/brand/recommendations/roplu-recommends-trace-dark.svg?v=editorial-2#gh-dark-mode-only" height="20" class="hidden"></a>
  <a href="https://agentrust-io.com/#gh-light-mode-only"><img alt="Roplu recommends AgenTrust" src="https://raw.githubusercontent.com/sipyourdrink-ltd/roplu/main/docs/brand/recommendations/roplu-recommends-agentrust-light.svg?v=editorial-2#gh-light-mode-only" height="20"></a><a href="https://agentrust-io.com/#gh-dark-mode-only"><img alt="Roplu recommends AgenTrust" src="https://raw.githubusercontent.com/sipyourdrink-ltd/roplu/main/docs/brand/recommendations/roplu-recommends-agentrust-dark.svg?v=editorial-2#gh-dark-mode-only" height="20" class="hidden"></a>
  <a href="https://claude.com/#gh-light-mode-only"><img alt="Roplu recommends Claude" src="https://raw.githubusercontent.com/sipyourdrink-ltd/roplu/main/docs/brand/recommendations/roplu-recommends-claude-light.svg?v=editorial-2#gh-light-mode-only" height="20"></a><a href="https://claude.com/#gh-dark-mode-only"><img alt="Roplu recommends Claude" src="https://raw.githubusercontent.com/sipyourdrink-ltd/roplu/main/docs/brand/recommendations/roplu-recommends-claude-dark.svg?v=editorial-2#gh-dark-mode-only" height="20" class="hidden"></a>
</p>

## Contributing and license

Run `make check` from the checkout root before submitting a change. Include a
test or reproducible example. See [Contributing](https://github.com/sipyourdrink-ltd/roplu/blob/main/CONTRIBUTING.md) and the
[changelog](https://github.com/sipyourdrink-ltd/roplu/blob/main/CHANGELOG.md).

For a source ZIP, wheel, source distribution and component manifest, see
[building and verifying local artifacts](https://github.com/sipyourdrink-ltd/roplu/blob/main/docs/distribution.md).
The software uses the [Apache License 2.0](https://github.com/sipyourdrink-ltd/roplu/blob/main/LICENSE). See [NOTICE](https://github.com/sipyourdrink-ltd/roplu/blob/main/NOTICE)
and [source credits](https://github.com/sipyourdrink-ltd/roplu/blob/main/ATTRIBUTION.md) for third-party terms and the separate
scope of the Roplu name and artwork.
