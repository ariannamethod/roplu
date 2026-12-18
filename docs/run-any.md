# Run on the first eligible local slot

Use `run-any` when a workload may use any of several reviewed slots in one
existing Roplu home. Supply the slot IDs in preference order. Selection and
reservation happen in one SQLite writer transaction, so concurrent callers
cannot both claim the same slot.

```sh
roplu --home /absolute/roplu-state --json run-any examples/workload \
  --resource test-1 --resource test-2 --task trial-1
```

The directory contains the same top-level `.cjs` tests accepted by `run`.
`--task` is required. Supply 1–64 unique IDs using repeated `--resource`
arguments. Every listed slot must already exist in this home, including
slots after the first usable candidate. An unknown or malformed ID rejects
the request before any reservation is committed.

## Admission and result

Roplu checks candidates in the supplied order. It skips slots with an
outstanding reservation, including `HOLD`, and slots whose worker is drained,
unhealthy, stale, missing a valid heartbeat or incompatible with the local
Docker profile. A global drain blocks the entire request. Roplu never changes
worker health or drain settings during selection.

The first eligible slot receives one durable attempt and a `RESERVED` event.
Both commit together. The existing duplicate guard prevents the same task
and input from being active on another slot, even when that slot is outside
the candidate list. The returned attempt includes the chosen `resource_id`;
keep that record and its original attempt ID.

If no candidate is eligible, the command exits with status `2`, reports
`No eligible candidate slot`, and admits nothing. It does not wait for a slot
to become free. Inspect `advice` and `pending` to understand current capacity.
Docker and pinned-image preflight still apply before reservation.

## After a slot is reserved

The existing execution and cleanup rules apply. Roplu dispatches the workload
once on the selected slot. A failed test, timeout, lost reply or uncertain
cleanup never triggers another candidate. In particular, `HOLD` continues
to occupy its original slot until the original attempt can be reconciled.

Exit status is `0` for a successful, released attempt, `1` for a verified
failed, cancelled or timed-out attempt after release, and `3` for unresolved
execution or cleanup. Admission and input errors use `2`.

If the client disconnects before recording the result, inspect `attempts`
and match the original task and input before acting. Do not automatically
repeat `run-any`: an invocation after release requests a new attempt.
Use the original attempt ID with `reconcile` to recover existing work.

## Scope

Each home uses one Docker engine. Its workers are logical groups of local
slots. Candidate order expresses the operator's preference; this command
does not measure hardware load or distribute work to other hosts. It creates
no queue and performs no automatic retries.

`run RESOURCE DIRECTORY` continues to target exactly one explicit slot.
Scheduled occurrences, paired peers and temporary providers retain their
existing contracts.
