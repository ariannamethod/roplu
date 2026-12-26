# Pair one trusted Docker host

Use this path when the controller and Docker worker are on different machines you operate. A peer runs one approved Node test at a time. The host owns its Docker Engine, image cache and SQLite state. An [inventory report](collect-inventory.md) alone cannot run a test.

## 1. Prepare both ends

Install the same reviewed preview on each machine. Follow the [offline worker installer](../deployment/peer/README.md) on the Docker machine after preparing the [pinned Node image](install.md#run-the-included-test). Confirm that its doctor reports the expected platform. Keep the worker state directory `~/.local/share/roplu-peer` on a local disk and reserve it for this pairing.

Use an existing SSH destination you have verified with the host operator. The account must already have access to its local Docker socket. The example uses the SSH alias `lab-host`. Roplu requires a known host and non-interactive authentication. It starts a fixed worker process for each request. No worker service listens on a network port. A dedicated account is preferable because the account itself has Docker privileges.

Choose one absolute controller state directory. Keep using it across restarts. Replace `roplu` with the installed executable path if necessary.

```sh
state="$HOME/.local/share/roplu-controller"
roplu --home "$state" --json peer enroll lab-one --platform debian --ssh lab-host
roplu --home "$state" --json peer list
```

Expect one peer with a recent heartbeat. For a NAS, select `--platform nas`. An unconfirmed enrollment must be retried with the same name, platform and destination. If the retry, a later heartbeat, `peer resume` or `peer run` stays unconfirmed, run [doctor](doctor.md) on the Docker machine. An engine that doctor refuses is refused here too, without a reason in the reply. An unconfirmed `peer run` stays pending until you [recover it](#3-recover-after-a-disconnect). A different pairing or Docker daemon is refused. Never clone the live database or enroll a replacement to recover a lost reply.

## 2. Run one example

```sh
roplu --home "$state" peer heartbeat lab-one
roplu --home "$state" --json peer run lab-one --task first-check
roplu --home "$state" --json peer history
```

Keep the 32-character operation ID. The sample should finish with `SUCCEEDED` and `RELEASED`. A failed test can also release its slot. A duplicate task name is refused across peers, except after confirmed non-dispatch (`NOT_STARTED`). Choose a new name only when you intend another run.

The controller stores intent before transport. The worker pairs the operation ID with the task, input revision and Docker daemon. On receipt, the controller checks those fields, the event sequence, release evidence and the digest and length of returned artifact bytes. SSH authenticates the connection. Digests alone cannot prove that a host is honest.

## 3. Recover after a disconnect

Open [Fleet → Peer jobs](console.md#inspect-a-remote-job) or run `peer history`. Find the original task and set `operation` to its exact ID. History keeps every unresolved job and the latest 100 closed jobs. Older receipts remain addressable by ID.

```sh
roplu --home "$state" --json peer recover lab-one "$operation"
roplu --home "$state" --json peer receipt "$operation"
roplu --home "$state" --json peer heartbeat lab-one
```

Recovery observes or settles the old attempt. It never starts another test. Read the phase before using the result.

| Phase | What to do |
| --- | --- |
| `PENDING` | Restore connectivity. Recover the same operation again. |
| `HOLD` or any other unresolved phase | Inspect the original worker and [local recovery evidence](operations.md). Keep the slot occupied until the evidence is conclusive. |
| `NOT_STARTED` | The worker recorded a barrier against late delivery of this ID. Refresh health before a deliberate new request. |
| `RELEASED` | Inspect the outcome and artifact. An interrupted reservation proven to precede dispatch can return `CANCELLED` with no container. Refresh health before new work. |

A successful recovery of pending work clears the previous admission check. A fresh heartbeat is required even if the slot was released. An expired heartbeat, a global drain or another pending operation also blocks work. The default heartbeat lifetime is 120 seconds. For run and recovery commands, exit 0 means a verified success, 1 a released failure, cancellation or timeout, 2 a rejected or unconfirmed request, and 3 an unresolved or unknown result. After an unconfirmed reply always check history.

## 4. Approve a different test

Review the [snapshot rules](install.md) and every top-level `.cjs` file. Calculate the revision with the installed Roplu Python environment on both machines. In this example `python` belongs to the installation.

```sh
python -c 'from pathlib import Path; from roplu.execution.workload import snapshot, revision; print(revision(snapshot(Path("examples/workload"))))'
```

After independent review, place the approved files on the worker under `~/.local/share/roplu-peer/approved/HEX`, replacing `HEX` with the 64 hexadecimal characters after `sha256:`. Use a new directory and keep the files unchanged. The controller sends the digest. The worker reads its approved local copy, checks the digest and refuses a mismatch.

```sh
roplu --home "$state" peer heartbeat lab-one
roplu --home "$state" --json peer run lab-one --task capacity-check --workload examples/workload
```

## 5. Pause or retire the pairing

```sh
roplu --home "$state" peer drain lab-one
roplu --home "$state" peer list
```

Drain blocks new work. Resolve outstanding jobs before retirement. To accept work again use `peer resume lab-one`. To permanently revoke this pairing use `peer revoke lab-one` instead. Retry an unconfirmed revocation with the same command. Both ends keep evidence. Revocation does not change the underlying SSH account. Retain the private state and use your normal account management process to remove any remaining access.
