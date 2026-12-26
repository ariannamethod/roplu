# Operate a local Roplu controller

**After an interruption, check pending work before submitting anything.**
Keep the original state directory and Docker Engine. Starting with a new
database hides outstanding reservations.

## Inspect the existing state

Use a fresh POSIX shell. Set `root` to the absolute directory from the
[install](install.md) or the exact run directory printed by the [demo](demo.md).
For a versioned installation use `bin="$ROOT/current/bin"` and your original
absolute `STATE` instead of the first two assignments. If you used a TOML
file, add `--config "$CONFIG"` before `--home` in the function.

```sh
bin="${root:?Set root to the existing installation}/controller/bin"
STATE="$root/state"
roplu_here() {
    test -s "${STATE:?}/state.sqlite3" || { echo "Check STATE" >&2; return 2; }
    "${bin:?}/roplu" --home "$STATE" "$@"
}
roplu_here --json status
roplu_here --json advice
roplu_here pending
roplu_here --json events --after 0
```

Confirm the expected workers and slots. Use this same function for commands
suggested by the dashboard or advice. Events come in pages of up to 100.
Replace `0` with the last processed `seq` to fetch the next page.

### Count blocked slots

Run `roplu_here --json advice --summary` against an existing state directory
to see why apparent capacity is unavailable. For example, a worker with two
free slots can be draining while a third slot is held for recovery.
In that case `blocked_by` contains `{"hold": 1, "worker_drain": 2}`.
The summary omits worker, slot, task and attempt identifiers.

The `roplu.capacity-summary.v1` report counts each blocked slot once.
An existing lease or hold takes precedence over global drain, then worker
conditions. The sum of the blocker counts plus `eligible` equals `total`.
`health_counts` counts workers. `pending_count` counts recovery plan entries.
Neither count adds to the number of blocked slots. A missing database
returns an error without creating a new state directory.

Check the observation time, heartbeat window and warnings. Run
`roplu_here --json advice` locally to identify affected slots and
`roplu_here pending` to inspect unfinished work. The summary never
reserves capacity, changes a drain flag or contacts Docker.

| Observation | Meaning |
| --- | --- |
| `FREE` | The slot has no outstanding reservation. |
| `counts.eligible` | Free slots with a fresh healthy worker, supported Docker profile and no worker or global drain. Check `blocked` in the advice output for the first blocker per slot. |
| `counts.active` | Leased and held slots combined. A held slot still counts against capacity. |

These snapshots do not probe Docker. Submission checks Docker and rejects a
task and input revision already reserved on any slot. A deliberate repeat is
possible after verified release.

Match `roplu_here resources` to `roplu_here workers` and set `worker` to
the worker ID. Heartbeats expire after 120 seconds by default. There is no
background collector. Record `roplu_here heartbeat "$worker"` only after
checking worker health. Pause new work with `roplu_here drain "$worker"`,
then `roplu_here resume "$worker"` when ready. Neither releases a slot.
`roplu_here lost "$worker"` marks a lost worker and holds its work.
`roplu_here expire` applies holds across **all** stale workers.

## Inspect the dashboard

On a [trusted single-operator host](operator-access.md), run
`roplu_here serve --port 0`. Open the printed loopback URL locally. Anyone
with access to the port can read artifacts. Stop serving with Ctrl+C.

In **Attempts**, search by task or ID across the latest 100 attempts and
all unreleased ones. Select a task to inspect events, artifact verification
and the cleanup receipt. Close the detail view and select **Refresh** for
a fresh snapshot. Automatic refresh polls every ten seconds when active.

- `/healthz` checks that the server can read SQLite. Check worker health
  separately at `/api/v1/status`.
- `/api/v1/events?after=0` uses the same exclusive cursor as the CLI.
- `/metrics` exposes Prometheus gauges. Check `roplu_slots{state="HOLD"}`
  and `roplu_workers{health="STALE"}`. Committed CPU and memory reflect
  the limits reserved for outstanding work.

## Cancel or recover an attempt

Set `id` to the full attempt ID from `pending` or `roplu_here attempts`.
Inspect `roplu_here --json attempt "$id"` and match the task and slot.
To request cancellation, use `roplu_here cancel "$id"` in a second shell
with the same setup. Check `cancel_requested` and the final record.
The running controller may still own cleanup. Ctrl+C on a run can interrupt
the controller without cancelling the worker.

```text
pending
├─ No matching attempt → Check attempts and events. Confirm the ID and outcome.
├─ Original controller still running → Let it finish or request cancellation.
├─ action = review → No STARTING event. Review before withdrawing.
└─ action = reconcile → Restore access to the original engine.
   └─ roplu_here reconcile "$id"
      ├─ RELEASED → Check the outcome and verified artifact.
      └─ Still pending → Inspect the reason. Preserve state and investigate.
```

Reconciliation checks existing work and never reruns tests. It stops a
container that still runs after a cancellation request or the controller's own
timeout, and removes an exited one. Release requires terminal
evidence, a verified artifact and confirmed absence of the bound container.
Read the result with `roplu_here artifact "$id"`. A released `UNKNOWN` leaves
the test result unresolved. For execution commands, exit 1 can mean released
`FAILED`, `CANCELLED` or `TIMEOUT`. Exit 3 warrants inspection.

### What an exit code proves

An exit code alone proves little. A signal, a rejected input or the engine
itself can also end a container. After its test run the worker therefore
writes one line to the container's log. It names the attempt, the digest of
the input that the worker read and its exit code.

Two facts decide the outcome before any exit code, in this order:

1. A cancellation request: `CANCELLED`.
2. The controller's own timeout: `TIMEOUT`. The attempt is on `HOLD` from then
   until the container has stopped.

Otherwise Roplu looks in the log for the exact line that matches the attempt,
its input and the exit code that the engine reports. Two lines with different
codes confirm neither. A stored outcome is final. A later hold, cancellation
request or failed cleanup does not change it. A hold keeps its first cause. If
a controller reaches its timeout during another hold and is then lost or cannot
confirm the stop, that timeout is not on record, so recovery does not stop the
container. Either the worker's own deadline ends it and the line decides, or
`cancel` ends it.

| Exit code | What the matching line confirms | Outcome |
| --- | --- | --- |
| `0` | The test run passed. | `SUCCEEDED` |
| `1` | The test run failed after every test file had started. Usually a test failed, but Node's test runner also exits with 1 when it fails itself. | `FAILED` |
| `2` | The test run was killed after a test file had started. The kill can come from outside the test, and other test files may not have run. | `FAILED` |
| `124` | The worker's deadline passed after a test file had started. | `TIMEOUT` |

A test file counts as started once Node runs its process, even if the file then
fails to load.

Without that line, or with any other code, the outcome is `UNKNOWN`. The
record keeps the code and the slot is still released after cleanup. `UNKNOWN`
does not say that a test failed. Earlier releases had no such line. Unless a
cancellation, a timeout, a lost dispatch or a lost worker came first, those up
to 0.3.2 recorded 0 as `SUCCEEDED` and any other code as `FAILED`, even for an
end that nobody had observed. Existing records are not rewritten.

The line also settles an attempt whose end nobody watched, for example after
a lost dispatch, a lost worker or an unreachable engine. It shows that the
worker received the whole input, so reconciliation records the real outcome.
The outcome is still `UNKNOWN` in these cases:

- The engine or the host went down before the engine recorded the exit, and
  the code that the engine reports later does not match the line.
- A signal ended the worker before it wrote the line, for example because the
  engine was stopped or the container was killed.
- The worker had no result to confirm. It exits with 2 and writes no line if
  it rejects its input, or if it loses its test runner or reaches its deadline
  before the first test file starts. The same happens if the runner exits by
  itself before every test file has started, for example because it cannot
  start one or because it caught a `SIGTERM`.
- Other output pushed the line out of the log, which holds about 16 KB.
- The log took no data for a second. The worker then exits without the line.
- An earlier release created the container, without a log, and had not stored
  an outcome yet.

If the line could still decide the outcome but the engine cannot show the log,
the attempt stays on `HOLD` and the next reconciliation asks again. If the log
stays unreadable, `cancel` releases the slot and records `CANCELLED`. A
controller cannot cancel a job on a [paired host](peers.md). Run
`roplu --home ~/.local/share/roplu-peer cancel ID` on that host with the same
ID, then `peer recover` on the controller.

The line protects against a lost or invented exit code, not against the test
itself. Test code runs as the same user as the worker and could write such a
line. Run [reviewed workloads](../SECURITY.md) only.

Docker writes an exit code itself when it crashes and loses track of a
container. Current releases write 255. Docker Engine 24.0.0 to 24.0.2 writes
0, which looks like a passing test, so preflight refuses those releases for
new work ([moby/moby#45801](https://github.com/moby/moby/pull/45801)).
If one takes over during a run, such a 0 counts only if the worker's line
confirms it. Attempts that already started there can still be reconciled, and
a fleet plan can still drain the host. If the engine crashed during a run
there, do not rely on a `SUCCEEDED` that Roplu 0.3.2 or earlier recorded.

`pids` must be at least 20 to start a test. With fewer processes and threads
the worker cannot run even one trivial test file: it hangs or fails without
running it. Commands for existing attempts still accept an older
configuration with a lower value.

### Continue a bounded recovery pass in Python

A held attempt can stay at the front of every page. With an existing
database and backend, call
`roplu.execution.restart.reconcile_pending(db, backend, limit=20)`.
Review the returned rows before requesting another page. For a nonempty
page, pass `after_id=rows[-1]["id"]` to continue on the same daemon.
The cursor remains valid after release. An unknown, undispatched or
foreign attempt raises `ValueError`.

Each call takes a fresh snapshot in creation order, breaking ties by ID.
The limit is 1–100. An empty page ends this pass. Omit `after_id` to
revisit earlier holds or newly eligible work behind the cursor. Each
attempt keeps its own lock and checks. No pass resubmits work.

## Withdraw an unstarted attempt

Check the exact ID, task, revision and slot in `roplu_here --json attempt "$id"`.
If its owner is gone and the run is no longer wanted, use
`roplu_here --json withdraw "$id"`. A live lock owner takes precedence.
The command never launches a test. Read the resulting `terminal.non_execution`.

| Evidence | Decision |
| --- | --- |
| No STARTING event | `NOT_DISPATCHED`. Release without Docker. No cleanup or exit is claimed. |
| STARTING but no RUNNING event | Recover a lost create reply by exact name if necessary. Verify identity, created state and zero start timestamp. Stage `NEVER_STARTED`, remove without force and require absence on the same daemon. |
| Staged withdrawal interrupted | Use `roplu_here reconcile "$id"` to check the saved bytes and finish cleanup. A changed identity or conflicting observation blocks release. |
| Start authorized, missing create evidence or missing terminal result | Preserve the slot. Restore the original engine and reconcile the same ID. An absent container alone proves no result. |

A successful withdrawal returns 0 and a verified `CANCELLED` record with
no exit code. Repeating it returns the original evidence. A previously
executed attempt cannot be withdrawn. A refusal leaves the slot's ownership
unchanged. Treat a missing proof as an incident. Preserve the original state
and engine records and keep admission drained during investigation. Do not
edit SQLite, remove containers by hand or resubmit unresolved work. If the
evidence cannot be recovered, the slot remains held and maintenance stays
blocked. Elapsed time never authorizes reuse.

## Update without losing history

Follow the [offline upgrade procedure](upgrades.md) only with a prepared
`current` symlink and trusted, schema-compatible versions. Run each step
separately. Stop on any failure.

1. Record `readlink "$ROOT/current"`. Run `"$bin/roplu-admin" --home "$STATE" drain`.
   Require `drain=true`, `counts.active=0` and zero pending jobs on every
   peer in `roplu_here --json status`. Check `roplu_here peer history` for
   unresolved jobs and use `roplu_here peer recover NAME ID` for each original
   operation. Only `RELEASED` and `NOT_STARTED` close peer jobs. Local holds
   and unresolved peer jobs block backup, activation and kit removal.
2. Quiesce services and writers. Choose a new absolute `BACKUP` path outside
   state. Run `"$bin/roplu-admin" --home "$STATE" backup "$BACKUP"` and
   retain the returned digest separately.
3. Set `NEXT` to the exact installed version. Run
   `"$bin/roplu-admin" --home "$STATE" activate "$ROOT" "$NEXT"`.
   Verify the link, version, drain and idle status again. If interrupted
   or rollback is uncertain, stay drained and keep services offline.
4. Restart and check dependent services. Only after acceptance run
   `"$bin/roplu-admin" --home "$STATE" resume`. Recheck status.
   To revert code, repeat the procedure with the previous version.
   Restore snapshots only into a new home for disaster recovery. Account
   for all work since the snapshot before resuming.

If `roplu-admin restore` fails while publishing the snapshot, it tries to
remove the empty home it just created. After correcting the failure, retry
manually at the same path only if it is absent. If a directory or database
remains, keep services offline and inspect it before proceeding. A directory
sync error can occur after the database has been installed.

## Read the monitoring signals

The overview leads with eligible slots. A free slot can still be ineligible
during local drain, on a draining worker or after the last heartbeat expires.
An expired heartbeat makes current health uncertain. Review Workers before
deciding what to do. Open Settings to inspect local metrics, events, status
and the controller API description.

Metrics describe a snapshot. The six gauge families are workers, slots,
attempts, outcomes, committed CPU cores and committed memory in bytes.
Committed resources measure reservations, not utilization. Keep attempt IDs
out of metric labels. Read events in sequence order and look up the execution
record by its original attempt ID. A status snapshot is the authority for
eligible capacity. No external telemetry destination is configured by default.
