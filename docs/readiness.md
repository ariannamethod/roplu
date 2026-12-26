# Roplu readiness matrix

One trusted operator can run a
bounded Node test on a local Docker worker, inspect the result and reconcile
an interrupted attempt. Explicit withdrawal covers proven non-execution.
An uncertain launch can still block its slot and maintenance. Start with the [worked example](demo.md).

The [provider guide](providers.md) covers all 33 inventory entries, with
evidence by execution mode. The [recovery drill](guest-agent.md) is the
only in-guest model workflow exercised across AWS, Google Cloud and OCI.

## How to read the evidence

Each row covers only the named behavior. **REPRODUCED** means that a check
passed in the stated environment. **EXPERIMENTAL** means implementation
exists with limited validation. **PLANNED** means the work remains unimplemented.
**BLOCKED** identifies a concrete obstacle. **EXCLUDED** marks a deliberate
scope boundary. This matrix grants no publication or production approval.

- **Host** means macOS ARM64, Darwin 27.2.0, Python 3.12.8, local SQLite
  and uv 0.14.0 for builds. Tests use temporary state. A simulated engine
  supplies observations without running a container.
- **Docker** adds Docker Desktop 29.10.1 with a Linux ARM64 engine and the
  cached, digest-pinned Node 22.24.0 image. **Browser** adds Chrome 159 on
  the same host, using IPv4 loopback.
- The [module catalog](modules.md) maps names under `src/roplu/`. Test filenames
  resolve under `tests/`. Other paths start at the checkout root.
  Origins describe earlier behavior or a design requirement. See
  [source credits](../ATTRIBUTION.md) for upstream code and changes.

From a checkout with the [check dependencies](dependencies.md) installed,
run the host suite first. To repeat an individual check, replace the final
`tests` argument with its path. The installer smoke test uses temporary
state and includes a loopback request.

```sh
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src:. python3 -m pytest -q -rs tests
python3 tools/check_install.py
```

After [preparing Docker](install.md#run-the-included-test), check platform
metadata and include the live cases. A skipped test supplies no live evidence.

```sh
PYTHONPATH=src python3 tools/check_platform.py
ROPLU_DOCKER=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src:. python3 -m pytest -q -rs tests
```

## Installation, state and capacity

| Feature | Origin | Implementation | Platform | Evidence | Readiness | Limitation |
| --- | --- | --- | --- | --- | --- | --- |
| Offline wheel and source build, fresh installation | Original | `pyproject.toml`, `deployment/install.sh` | Host | `tools/check_install.py` builds both, rejects a bad digest and occupied target, then checks CLI, assets and HTTP | REPRODUCED | Requires trusted inputs and a new environment. No system service installation. |
| Checkout Quick start | README walkthrough | [Quick start](../README.md#quick-start) | macOS ARM64, Python 3.12, local Docker | `python3 tools/check_quickstart.py` builds and installs the checkout wheel, runs the capacity test, verifies its artifact and checks one free slot | REPRODUCED | Requires the digest-pinned image in the local cache. Covers the included test and this checkout. |
| TOML settings and CLI defaults | Original | `state/config.py`, `cli.py` | Host | `test_config.py`, `test_defaults.py` check bounds, overrides and initial state | REPRODUCED | The operator selects a dedicated local home. The image is fixed. |
| Transactional state and event writes | Prior infrastructure regressions | `state/db.py`, `execution/attempts.py` | Host | `test_storage.py`, `test_state_files.py`, `test_lifecycle_review.py` exercise concurrent open, rollback and reopen | REPRODUCED | SQLite schema v1, one local disk. No distributed locking. |
| Node, worker and slot registration | Prior worker manager | `workers/registry.py`, `workers/inventory.py` | Host | `test_registry.py` races registration, rejects rebinding and checks occupancy | REPRODUCED | Operator declarations only. Registration creates no compute resources. |
| Heartbeats, worker drain and health thresholds | Prior worker manager | `workers/registry.py`, `workers/health.py` | Host | `test_registry.py`, `test_health.py` check drain persistence, timestamp offsets and sample thresholds | REPRODUCED | Manual reports and supplied samples. No background collector. |
| Worker loss and heartbeat expiry | Prior infrastructure regressions | `workers/health.py`, `execution/recovery.py` | Host | `test_health.py`, `test_recovery.py` simulate stale or missing workers and reopen held attempts | REPRODUCED | Explicit `lost` or `expire` holds work. Time alone never releases it. |
| Demo slot registration | CLI regression | `cli.py`, `execution/runner.py`, `execution/reservations.py` | Linux x86-64, Python 3.12 | Run the host suite above with `tests/test_defaults.py -k demo` to check failed preflight, drain, lost and stale workers, and explicit recovery | REPRODUCED | Real SQLite and a simulated engine. Live Docker cleanup is covered separately. |
| Free slots, eligibility and outage advice | Prior worker manager | `api/views.py`, `workers/planning.py` | Host | `test_views.py`, `test_planning.py` compare free and eligible counts under stale health, drain and profile changes | REPRODUCED | FREE means unoccupied. Advice uses recorded state without checking Docker or a proposed task. |
| Capacity summary | Original | `workers/planning.py`, `cli.py` | macOS 27.2.1 ARM64, Python 3.12 | `test_planning.py` covers an empty fleet, heartbeat expiry, a hold, drain precedence and a missing database | REPRODUCED | Counts one first blocker per slot in a local snapshot. No live capacity probe. |
| Exclusive reservation and duplicate suppression | Prior infrastructure regressions | `execution/reservations.py`, `state/db.py` | Host | `test_admission.py`, `test_attempts.py`, `test_concurrent_handoff.py` race clients on one and two slots, reopen and retry | REPRODUCED | One outstanding reservation per slot and per task plus input. A new attempt is allowed after release. |
| Explicit candidate-slot selection | Local admission contract | `execution/selection.py`, [operator guide](run-any.md) | Linux x86-64, Python 3.12, local SQLite | `test_selection.py` races callers, rejects duplicates, rolls back failed event writes and preserves uncertain dispatch on the original slot | REPRODUCED | One Docker engine per home; ordered preference, no load balancing, fairness, waiting queue or automatic retry. |
| Local contention measurements | Original | `tools/measure.py` | Host | [Measurement procedure and sample](measurements.md) check four-way races, committed events and read latency | REPRODUCED | Synthetic single-process measurements. No sustained throughput estimate. |

## Execution and recovery

| Feature | Origin | Implementation | Platform | Evidence | Readiness | Limitation |
| --- | --- | --- | --- | --- | --- | --- |
| Local engine and cached image preflight | Prior worker manager | `execution/local_engine.py`, `execution/docker.py` | Docker | `roplu doctor` and `tools/check_platform.py` inspect the cache. `test_transport.py` simulates endpoint and engine changes | REPRODUCED | Unix socket only. Architecture metadata cannot prove workload compatibility. |
| Named prerequisite findings | Local preflight contract | `execution/doctor.py`, `execution/preflight.py`, [doctor guide](doctor.md) | Linux x86-64, Python 3.12, simulated Docker observations | `test_doctor.py` checks missing prerequisites, unknown observations, identity changes, bounded calls and no state initialization | REPRODUCED | Metadata inspection only. An image-inspection error does not prove the image is absent. No automatic repair. |
| CommonJS snapshot and input digest | Original | `execution/workload.py` | Host | `test_workload.py` checks names, links, size and digest against input bytes | REPRODUCED | Up to 32 top-level .cjs files, at least one .test.cjs, 256 KiB encoded. No dependency installation. |
| Single-use container and resource limits | Prior worker manager | `execution/docker.py`, `worker.cjs` | Docker | `test_docker.py` checks CPU, memory, PID and isolation arguments. `test_docker_live.py` runs the profile | REPRODUCED | Tests exercise the configured profile. They do not measure every limit under load. Trusted workloads only. |
| CLI test run, exit and cleanup | Original | `cli.py`, `execution/runner.py`, `examples/workload` | Docker | [Run the capacity fixture](demo.md) from the installed wheel. `test_docker_live.py` checks success, assertion failure, terminal evidence and absence | REPRODUCED | Fixed Node test command. A failed test can release its slot after verified cleanup. |
| Outcome confirmed by the worker | Original | `worker.cjs`, `execution/runner.py`, `execution/docker.py`, [exit codes](operations.md#what-an-exit-code-proves) | Host, simulated engine, local Node and Docker | `test_worker_exit_codes.py` runs the worker itself and checks its code and line after a pass, a failure, a killed test run, a deadline, rejected input, a test file that Node cannot start and a log that takes no data or takes it late. `test_runner.py` maps all 256 exit codes with and without that line, unwatched ends, cancellation and the controller timeout. `test_unwatched_exit.py` recovers a simulated engine crash through the Docker backend and replaces the engine during a run. `test_live_recovery.py` and `test_worker_deadline.py` read the line from a real container | REPRODUCED | Unless a cancellation or the controller timeout decides, the outcome without a matching line is UNKNOWN, even if the test had finished. Exit 1 can also come from Node's test runner itself. Test code could write the line itself. Trusted workloads only. |
| Refusal of engines that misreport a crash | Original | `execution/local_engine.py`, `execution/doctor.py` | Host, simulated engine | `test_docker.py` and `test_doctor.py` refuse Docker Engine 24.0.0 to 24.0.2 and unrecognized releases for new work and keep cleanup available | REPRODUCED | Checks only the release that the engine reports, and only before a test starts. |
| Controller timeout | Prior infrastructure regressions | `execution/local_engine.py`, `execution/runner.py` | Host and Docker | `test_docker_live.py` runs a slow fixture with a two-second limit and checks TIMEOUT, removal and release. `test_runner.py` loses the stop request or the controller after the limit and lets recovery finish | REPRODUCED | The limit applies to attachment. Cleanup and observation can take longer. |
| Independent worker deadline | Prior infrastructure regressions | `worker.cjs`, `execution/docker.py` | Docker | `test_worker_deadline.py` observes exit 124 for a slow test and exit 2 for open stdin, with a one-second worker timer and 12-second host budget | REPRODUCED | No host crash was induced. A confirmed 124 shows that a test file had started. It is recorded as TIMEOUT unless a cancellation decides first. |
| Cancellation while attached | Prior worker manager | `execution/recovery.py`, `state/locking.py` | Docker | `test_live_cancel.py` observes a running container, requests cancellation from a peer and checks the persisted result and absence | REPRODUCED | A cancellation request alone cannot release capacity. The attached owner retains cleanup authority. |
| Hold and reconcile after lost replies | Prior infrastructure regressions | `execution/recovery.py`, `execution/runner.py`, `execution/attempts.py` | Docker | `test_live_recovery.py` injects errors after real execution and removal, reopens state, reconciles to the worker's own result and replays old receipts against a successor | REPRODUCED | Injected communication failures only. Recovery never resubmits the input. |
| Incomplete dispatch or uncertain identity | Prior infrastructure regressions | `execution/attempts.py`, `execution/recovery.py` | Host | `test_recovery.py`, `test_runner.py` simulate missing bindings, changed daemons, incomplete evidence and unconfirmed removal | REPRODUCED | Missing evidence or a changed daemon still blocks release. |
| Withdraw an unstarted attempt | Original | `execution/withdrawal.py`, `execution/recovery.py`, `execution/docker.py` | Host and Docker | `test_withdrawal.py`, `test_withdrawal_review.py`, `test_withdraw_created.py`, `test_docker_withdraw.py` cover locks, receipt checks, lost create and cleanup replies and real unstarted removal | REPRODUCED | Requires an explicit operator command. No withdrawal after start authorization. |
| Pending plan and bounded recovery pass | Prior worker manager | `execution/restart.py`, `cli.py` | Host | `test_restart.py` and `test_recovery.py` check bounds, daemon filtering, tied timestamps, locked and released cursors, and no replay with a simulated engine | REPRODUCED | CLI reconciliation targets one ID. Python callers can [continue explicitly](operations.md#continue-a-bounded-recovery-pass-in-python) with the last ID. |
| Standalone worker image | Original | `deployment/worker.Dockerfile`, `worker.cjs` | Docker | [Build locally](worker-image.md), run as UID 1000 with the capacity fixture and a throwing test, and check exits 0 and 1. `test_image_contract.py` checks the recipe | REPRODUCED | Optional smoke image. The CLI uses the pinned base directly. |

## Evidence and operator interfaces

| Feature | Origin | Implementation | Platform | Evidence | Readiness | Limitation |
| --- | --- | --- | --- | --- | --- | --- |
| Execution record and event history | Prior infrastructure regressions | `evidence/records.py`, `docs/execution-v1.schema.json` | Host | `test_records.py` checks held and released records, digest changes and inconsistent receipts. [Demo](demo.md) verifies a completed record | REPRODUCED | Consistency checks do not authenticate the producer. Validate the schema and original artifact separately. |
| Result bytes and exclusive file export | Prior worker manager | `evidence/artifacts.py`, `execution/attempts.py` | Host | `test_export.py` compares bytes and digests, detects corruption and races two exports | REPRODUCED | Compact results omit raw logs. Export requires a new filename. |
| File-only record and artifact verification | Independent evidence rechecking | `evidence/verification.py`, `cli.py` | Linux, Python 3.12, synthetic engine | `test_file_verification.py` exercises exact CLI export, changed bytes, independent attempt ID, malformed records and preserved failed/held outcomes without opening state | EXPERIMENTAL | Included since 0.3.2. Inputs are regular files up to 1 MiB each. Checks consistency, not producer identity or task acceptance. |
| CLI text and JSON views | Original | `cli.py`, `api/views.py` | Host | `test_interfaces.py` compares CLI status, records and events with loopback responses. [Demo](demo.md) checks human-readable status | REPRODUCED | Status includes the recent history and all active attempts. Use an ID for older records. |
| Read-only HTTP and OpenAPI | Original | `api/server.py`, `api/gates.py`, `openapi.json` | Host | `test_api.py` checks GET results, original artifact bytes and refusal of writes. `test_gates.py` checks request and response policies | REPRODUCED | [Loopback only](operator-access.md). Any process with access to the port can read data. |
| Local Python client | Original | `api/client.py` | Host | `test_interfaces.py` reads real loopback responses for synthetic attempts. `test_client.py` simulates malformed responses and transport errors | REPRODUCED | Read operations only. |
| Health, metrics and lifecycle events | Prior worker manager | `api/metrics.py`, `api/server.py` | Host | `test_metrics.py`, `test_api.py` check fixed labels, committed resources, health and exclusive event cursors | REPRODUCED | CPU and memory figures are commitments. Health checks local state. No live utilization sampling. |
| Dashboard and attempt details | Original | `static/index.html`, `static/app.js`, `static/style.css` | Browser | `test_dashboard.py` checks served controls and assets. Open [demo details](demo.md) at 390, 768 and 1440 px and compare the attempt ID, both digests and release | REPRODUCED | Polling only. Browser checks cover synthetic records and one completed local fixture. |

## Extensions, maintenance and deployment limits

| Feature | Origin | Implementation | Platform | Evidence | Readiness | Limitation |
| --- | --- | --- | --- | --- | --- | --- |
| Exporter v1, JSON Lines and CSV | Original | `integrations/extensions.py`, `integrations/exporters.py`, `tools/export_record.py` | Host | `test_extensions.py` checks format, copying, errors and byte limits. Pipe a [demo record](demo.md) to the tool with `--format jsonl` or `--format csv` | REPRODUCED | Trusted in-process exporters. CSV omits verification evidence. |
| JUnit execution summary | Verified record export | `integrations/exporters.py`, `cli.py`, [CI guide](ci-reports.md) | Linux x86-64, Python 3.12, temporary local state | `test_junit.py` checks released, failed, held and unknown records, damaged artifacts, XML output and CLI exit status | REPRODUCED | One summary testcase per attempt, no invented test detail or duration. GitLab/Jenkins examples follow their documented interfaces; hosted instances have not been exercised here. |
| Backend v1 for additional implementations | Original | `execution/backend.py`, `execution/runner.py` | Host | `test_extensions.py` compares method signatures. `test_runner.py` exercises a simulated backend against the [contract](extensions.md) | EXPERIMENTAL | Only local Docker has executed a real workload. No third-party backend qualification. |
| Artifact URI handling | Upstream Bernstein | `evidence/artifact_uri.py` | Host | `compat/test_artifact_uri.py` checks parsing, canonical forms, patterns and deterministic references | REPRODUCED | URI handling alone transfers no artifacts. |
| Offline Bernstein task, report and receipt | Bernstein 4.0.4, 4.0.0 and 3.20.0 report contracts | `integrations/bernstein.py` | Host | With the pinned library and dependencies, run `PYTHONPATH=src python3 tools/check_bernstein.py` to post and verify a local fixture. `test_bernstein.py` checks mismatches | REPRODUCED | Real library, synthetic task and execution, temporary evidence store. No live task mutation, orchestration or acceptance. |
| Distribution manifest verification | Upstream Yople | `tools/verify_dist.py` | Host | `test_distribution.py` checks required file counts, hashes, duplicates and missing or extra files | REPRODUCED | Checks consistency with a supplied manifest. No signature or publisher authentication. |
| Reproducible source ZIP, sdist, wheel and checksums | Original | `tools/package.py` | Host | [Build twice](distribution.md) and compare all files. Reinstall the verified wheel with the offline installer | REPRODUCED | Same revision and local toolchain. No cross-platform reproducibility guarantee. |
| Component manifest | Original | `tools/sbom.py` | Host | `test_sbom.py` checks components, pinned inputs and deterministic generation. Validate output against the CycloneDX 1.5 JSON schema | REPRODUCED | Selected files and external runtime requirements. The container OS and transitive host packages are outside this inventory. |
| Global drain, offline backup and restore | Prior maintenance practice | `admin.py`, `state/maintenance.py` | Linux, Python 3.12 | `test_snapshots.py` and `test_maintenance.py` cover SQLite backup, digest validation, active-work refusal and a manual restore retry after a simulated link failure | REPRODUCED | Requires drained, idle state. Inspect any remaining restore directory and reconcile subsequent work before resuming. |
| Version activation and rollback | Prior maintenance practice | `state/upgrade.py`, `admin.py` | Host | `test_maintenance.py` switches a real symlink and tests failed probes with substitute CLIs. See the [upgrade procedure](upgrades.md) | EXPERIMENTAL | Same schema only. No full upgrade between released versions or live service rollback. |
| Capability descriptions and passive device reports | Prior worker manager | `workers/profiles.py`, `workers/devices.py` | Host | `test_capabilities.py` round-trips descriptions, preserves unknown connectivity and refuses unsupported workers | REPRODUCED | Metadata supplies no slots. No hardware interaction. |
| Edge relay interface | Original | `workers/profiles.py` | Host | Inspect the [digest-only contract](capabilities.md) and compare the transport flag in `test_capabilities.py` | EXPERIMENTAL | Only the Python protocol and digest type exist. No forwarding or delivery evidence. |
| Native AMD64 worker execution | Original | `execution/docker.py`, `tools/check_platform.py` | Linux AMD64 target | `test_platform.py` simulates architecture aliases and mismatches | EXPERIMENTAL | Preflight recognizes AMD64. Linux AMD64 was exercised on one NAS. Other device and OS combinations remain unverified. |
| Debian AMD64 guest, upgrades and rollback | Original | `deployment/vm/` | QEMU TCG on ARM64 | [VM procedure](vm.md) exercises a real x86-64 kernel, Docker worker, offline activation, failed probe, rollback and persistent evidence | REPRODUCED | Isolated emulation only. No bootloader or OS update certification. Guest media excluded from public packages. |
| Per-host inventory review and registration | Original | `workers/fleet.py`, [review procedure](fleet.md) | Host and Docker | `test_fleet.py` checks conflicts, capacity, drift and competing writers | REPRODUCED | Local inventory changes only. Each machine has independent state. |
| Paired hosts and audit | Worker recovery | [Operator guide](peers.md), [console](console.md) | Linux x86-64 NAS over SSH and emulated Debian via serial | Lost reply, original operation and byte-verified record, fresh heartbeat, drain and guest revocation | EXPERIMENTAL | Single operator, one paired slot per host. No multi-tenant isolation or host crash guarantee. |
| Read-only inventory | Provider migration | [33 entries](collect-inventory.md) | Host | Export fixtures, 31 simulated provider reads and selected live CLI checks | EXPERIMENTAL | Replit and Deno require reviewed exports. No export grants execution. |
| Cloud recipes | Original | [Terraform and OpenTofu](../deployment/terraform/README.md), [four private VMs](../deployment/cloud/README.md) | Host | Both inventory CLIs and 15 mocked cloud plans. Separate Debian guests on AWS and GCP and an Ubuntu x86-64 guest on OCI passed registry checks | EXPERIMENTAL | No Terraform apply or hosted Docker worker proof. |
| Schedule, batch and edge | Prior workflow requirements | [Adapters](integrations.md) | Host | Paused Prefect definition, local Node, simulated Docker lifecycle and KV | EXPERIMENTAL | No active remote service or online schedule. |
| Workflow evidence link | Original | [Workflow guide](ecosystem.md), `integrations/workflow.py` | Host | `test_workflow.py` and `tools/check_ecosystem.py` in isolated 4.0.0 checks | EXPERIMENTAL | Requires a trusted task, compiled plan, accepted stage set and source hash. |
| Hosted continuous integration | Original | `.github/workflows/ci.yml`, `Makefile` | GitHub-hosted Ubuntu 24.04 | Same-repository PR [run 50278200206](https://github.com/sipyourdrink-ltd/roplu/actions/runs/50278200206) completed `check`, `console` and `inventory` successfully | REPRODUCED | Hosted PR validation is configured for forks; a fork-origin run has not been observed here. Operator and paired hosts remain outside this CI path. |
| Provider operations | Operator tools | [Provider guide](providers.md), `providers.py` | Mode-specific | Local runtimes, live VMs and contract tests are listed separately | EXPERIMENTAL | A listed provider does not imply a live deployment or support for every mode. |
| In-guest model drill | Yople recovery workflow | [Guest guide](guest-agent.md), `tools/guest_drill.py` | Debian x86-64 on EC2 and GCE, Ubuntu x86-64 on OCI | A 22-row snapshot passed through three VMs with seven model decisions and confirmed cleanup | REPRODUCED | Synthetic data, interactive handoffs, fixed tools and temporary outbound HTTPS. No production recovery guarantee. |
| Guest snapshot layout | Yople recovery workflow | [Local check](guest-agent.md#check-snapshot-layout-locally) | Linux x86-64, SQLite 3.46.1 | With 4 or 8 KiB default pages and auto-vacuum off or on, both snapshot tools produced two 4,096-byte pages and restored all 22 rows. | REPRODUCED | Local builds with scripted model choices. |
| Unattended agent scheduling, arbitrary inference and writable HTTP commands | Scope decision | No implementation | None | [Architecture](architecture.md) describes local dispatch. `test_api.py` checks read-only routes | EXCLUDED | The operator reviews cloud actions separately. |
