# Changelog

## 0.4.0 · Confirmed test results

- Record a test result only if a line that the worker writes to the container's log confirms the exit code. Unless a run was cancelled or reached the controller's own timeout, any end without that line is now `UNKNOWN` instead of `FAILED` or `SUCCEEDED`, for example rejected input or a crash of the engine. Commands that return the outcome then exit with 3. If the engine cannot show a log that could decide the result, the attempt stays on `HOLD` until a later `reconcile` can read it or you `cancel` it. [#30](https://github.com/sipyourdrink-ltd/roplu/pull/30), [#31](https://github.com/sipyourdrink-ltd/roplu/pull/31)
- Settle a test that finished after its sender was lost. If the worker's line confirms the result, reconciliation records it instead of `UNKNOWN`. [#31](https://github.com/sipyourdrink-ltd/roplu/pull/31)
- Record the worker's own deadline as `TIMEOUT` instead of `FAILED` if a test file had started, and as `UNKNOWN` if none had. A test runner that a signal killed after a test file had started is still `FAILED`. [#30](https://github.com/sipyourdrink-ltd/roplu/pull/30), [#31](https://github.com/sipyourdrink-ltd/roplu/pull/31)
- Refuse new work on Docker Engine 24.0.0 to 24.0.2, which can report a crashed test as passed, on releases that Roplu does not recognize, such as `24.0.3-1`, and with `pids` below 20. [#30](https://github.com/sipyourdrink-ltd/roplu/pull/30)
- Show a reason in the `attempts` table and the console's recovery view only while an attempt is on `HOLD`. [#30](https://github.com/sipyourdrink-ltd/roplu/pull/30)
- Remove the network when Amazon EC2, Google Compute Engine or Oracle refuses to create the VM. Repeat `cleanup` to close a run that an earlier release left on hold for this reason. [#28](https://github.com/sipyourdrink-ltd/roplu/pull/28)
- Add an experimental bridge to a disposable macOS guest. It runs from the source tree and needs a dispatcher that you supply. Live guests are not verified yet. [Guide](docs/experimental-guests.md) · [#19](https://github.com/sipyourdrink-ltd/roplu/pull/19)

### Before you upgrade

- Let running tests finish and reconcile held attempts first. An attempt that an earlier release started and left open has no line and ends as `UNKNOWN`, unless an outcome, a cancellation or a timeout was already stored.
- A custom backend must pass the attempt ID to its worker as `ROPLU_ATTEMPT` and implement `read_log`. Until it does, its test results are `UNKNOWN`.
- Upgrade paired hosts as well. If the Docker Engine there is one of the refused releases, upgrade it first. Otherwise the peer installer keeps the old Roplu release, which goes on accepting jobs under the old rule.

## 0.3.2 · Bounded recovery and portable records

- Continue a bounded recovery pass with the explicit `after_id` cursor. Persistent holds no longer prevent an operator from reaching later attempts. Each attempt is rechecked without redispatching work. [#17](https://github.com/sipyourdrink-ltd/roplu/pull/17)
- Verify portable execution records against exact local artifact files. Missing or changed files cannot pass the consistency check. Producer authentication remains separate. [#11](https://github.com/sipyourdrink-ltd/roplu/pull/11)
- Recheck the Docker daemon identity after inspecting a cached image. If the daemon changes, `roplu doctor` withholds readiness. [#12](https://github.com/sipyourdrink-ltd/roplu/pull/12)

## 0.3.1 · Snapshot restore

- If snapshot publication fails, `roplu-admin restore` tries to remove the empty directory it created. Retry manually at the same path only if it is absent. If anything remains, inspect it first. [#15](https://github.com/sipyourdrink-ltd/roplu/pull/15)

## 0.3.0 · Local operator workflows

- Choose the first eligible local slot from an explicit ordered list with `run-any`. Selection and reservation share one transaction. Once a slot is reserved, an uncertain dispatch keeps its original attempt; the command does not try the next slot.
- Export one verified attempt as a JUnit summary with `junit-report`. CI receives a nonzero exit status for failed work, unknown outcomes or incomplete cleanup. The report contains one execution summary, not invented per-test results.
- Diagnose first-use prerequisites with `doctor`: Docker CLI, local endpoint, engine identity and the pinned image. Structured findings identify failed and untested prerequisites without changing Docker or controller state.

## 0.2.1 · Offline receipt verification

- Accept Bernstein 4.0.4 task reports and verify the referenced artifact receipts offline.
- Verify Linux AMD64 Terraform and OpenTofu provider packages against their unpacked hashes in CI.

## 0.2.0 · Recovery across clouds

### Execution profiles

- Inspect [VM and service settings](docs/providers.md#execution-profiles) offline with `python3 -m roplu.providers profiles`. Review the final machine, image and network before you approve a temporary VM.
- Keep the [Node worker image pins](src/roplu/state/worker.toml) consistent across the controller, SSH bundle and deployment recipes.

### In-guest agents

- Run [one bounded recovery agent](docs/guest-agent.md) on a disposable CPU VM with pinned open weights. Bootstrap permits HTTPS downloads. The model runs in a fresh network namespace.
- Bind model turns, selected tools and the guest program to the provider receipt and Bernstein artifact. Keep handoffs on one execution profile and check each guest boot fingerprint.
- Add a private Bernstein board helper for the Yople recovery drill. Approval and provisioning stay separate. The original isolated Python mode remains available.

### Verified handoffs

- Carry a bounded, digest-checked JSON result between isolated cloud jobs. Verify a sequence of Bernstein reports against the original Yople stages with [the handoff checker](docs/cloud-handoffs.md).
- Check the exact Node execution result for Deno and Railway. An empty command channel can no longer produce a passing receipt.
- Exercise the Debian adapter with a local OpenSSH bridge, serial transport and Docker inside an emulated x86-64 guest.

### Provider operations

- Track one reviewed input, provider operation and teardown across restarts. The [matrix](docs/providers.md) separates cloud VM checks, existing hosts, local runtimes and contract tests.
- Match provider receipts to reviewed workflow stages and export a Bernstein report for independent review.
- Keep provider execution behind the operator CLI. Inventory, console, API and MCP permissions are unchanged.

## 0.1.0 · Controller baseline

- Added a local console with saved themes, keyboard navigation, sortable
  tables, audit filters and separate evidence for results and cleanup.
- Added an offline kit, a local metrics endpoint and reproducible packages.

- Added paired Docker hosts over SSH, a checked offline peer installer,
  approval by input digest and recovery of the original operation.
- Added Fleet, Recovery and Audit to the read-only console, including
  remote jobs and verification of previously saved receipts.
- Added 33 scoped inventory formats and 31 explicit live readers.
  Offline inventory never grants a worker slot.
- Added private VM recipes for AWS, Google, Azure and Oracle with mocked
  plans, plus optional Prefect, batch verification and edge receipt adapters.

- Added explicit withdrawal for abandoned reservations and containers
  proven never to have started. Recovery verifies stored evidence on retry.
- Tested an offline Debian AMD64 guest with a local Docker worker, a
  separate data disk and rollback between two controller versions.
- Included original license and notice files and expanded source credits
  for the distribution tests. Updated the software inventory.

### Local operation

The first development preview runs trusted CommonJS tests on a single
operator-controlled Docker host.

- Added SQLite worker registration, atomic reservations, heartbeat expiry,
  drain controls and per-attempt event history.
- Added resource limits and separate host and worker deadlines. Lost replies
  retain the slot until reconciliation can verify the result and cleanup.
- Added a local CLI, loopback read API, dashboard, metrics and execution
  records with separately verifiable result bytes.
- Added versioned exporters, offline Bernstein report mapping, and fixture
  contracts for edge and device capabilities.
- Added a digest-checked offline installer, drained snapshots and atomic
  version switching with health-based rollback for schema-compatible updates.

See the [readiness matrix](docs/readiness.md) for reproduced environments,
experimental features and blocked profiles.
