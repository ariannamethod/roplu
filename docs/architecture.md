# ADR 001 · Reserving a local test slot across failures

**Status** — Accepted for Roplu 0.1.0

## Context and decision

A Docker start can succeed just before the CLI loses its connection. If the
next invocation treats that timeout as a free slot, two tests could share a
resource. Keep each reservation in SQLite until the operator's CLI can prove
that the attempt has ended and cleanup is complete.

Each worker assumes one trusted operator, one host and one local disk. Each
CLI invocation can drive one attempt. Recovery requires an explicit command.
The core has no background scheduler or writable HTTP API. An optional [paired controller](peers.md) journals intent before sending a fixed request over SSH. The [Prefect adapter](integrations.md) handles scheduled admission separately.

```mermaid
flowchart LR
    Repo[Admitted local snapshot] --> CLI[Operator CLI]
    CLI -->|Reserve and record evidence| DB[(SQLite)]
    CLI -->|Local Unix socket| Docker[Docker Engine]
    Docker -->|Start pinned image| Test[Node test container]
    CLI -->|Snapshot via stdin| Test
    Test -->|Bounded result| CLI
    DB -->|Consistent read snapshot| API[Read-only loopback HTTP]
    API -->|JSON| UI[Bundled dashboard]
```

The runner accepts only small snapshots of top-level `.cjs` files. A versioned
wrapper unpacks them into tmpfs and runs a fixed `node --test` command in a
cached multi-architecture image pinned by digest. The container receives no host mounts
or Docker socket. The profile excludes dependency installation, remote
fetches and caller-selected commands. Persist a compact artifact and its
digest without raw logs. Serve the dashboard on IPv4 loopback only.

## Reservation and recovery

A `BEGIN IMMEDIATE` transaction checks eligibility and records the resource,
task, input digest, image digest, limits and Docker daemon identity. A partial
unique index permits one unreleased attempt per resource. The same transaction
rejects a second outstanding submission for the same task and input across
slots. A new request after release is a new attempt. There is no automatic
resubmission. Draining a worker blocks new reservations. Missing heartbeats
never free existing ones.

A free slot has no owner. The status field `counts.eligible` also applies
recorded health, heartbeat age, profile and drain checks. It does not contact
Docker. Registration and heartbeats are operator assertions. The runner
separately checks the local image and engine before admission.

```mermaid
stateDiagram-v2
    [*] --> RESERVED
    RESERVED --> VERIFYING : withdraw before dispatch
    STARTING --> VERIFYING : withdraw before start
    RESERVED --> STARTING
    STARTING --> RUNNING
    RUNNING --> VERIFYING
    VERIFYING --> RELEASED
    RESERVED --> HOLD
    STARTING --> HOLD
    RUNNING --> HOLD
    VERIFYING --> HOLD
    HOLD --> HOLD : controller timeout
    HOLD --> VERIFYING
    HOLD --> RELEASED : staged evidence and confirmed absence
    RELEASED --> [*]
```

An advisory lock per attempt serializes dispatch and recovery. A second
process can record a cancellation request and stop a verified running
container while the owner is attached. The owner retains cleanup authority.
Record the exact container ID before issuing start. SQLite cannot roll back a
Docker action. After an interruption, reconcile by observing Docker again
under the lock. Never rerun the workload during recovery. Keep ambiguous
attempts on `HOLD`. Append events and deduplicate receipts so late or repeated
reports cannot authorize release.

The CLI and worker enforce independent deadlines. The worker timer covers
stdin and the test process. When the CLI's limit expires, the controller
records a hold with that cause and only then requests a stop. The timeout
decides the outcome, so it has to survive a failed stop and a lost
controller. Reconciliation requests the stop again if the container still
runs. The timeout also replaces an earlier cause of a hold. The event history
keeps both. Release requires a matching ID and labels, observed terminal
state, verified removal and a stored artifact. If a crash follows staging, a
matching terminal receipt and artifact can survive on HOLD. The next check
must verify their consistency and confirm absence on the original daemon.
Record test outcome separately from cleanup.
A failed test can release its slot. A passing test with uncertain removal
must retain it. Unless a cancellation request or the controller's timeout
decides first, an exit code counts only if the worker confirmed it with its
own line in the container's log. Without that line the outcome is `UNKNOWN`.
See [what an exit code proves](operations.md#what-an-exit-code-proves).

### Explicit withdrawal

The dispatcher records STARTING before create and RUNNING before authorizing
a start. The operator can withdraw an abandoned reservation before STARTING
in one locked transaction. After STARTING and before RUNNING, Roplu requires
the exact container in its original created state on the original daemon.
It stages the receipt and artifact before cleanup, checks creation again,
removes without force and verifies absence. A lost removal reply can then
be reconciled. Neither path invents an exit code. Both preserve cancellation
and record WITHDRAWN before release. See [operation details](operations.md#withdraw-an-unstarted-attempt).

## Consequences

This favors exclusive use over availability. Lost evidence can block a
slot indefinitely if start was authorized or a create response cannot be recovered. The preview has no force-release path.
Any outstanding attempt prevents an offline upgrade. Local locking
simplifies coordination but cannot arbitrate between hosts. Compact artifacts limit exposure of test output at the cost
of less diagnostic detail.
