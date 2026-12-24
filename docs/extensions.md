# Local Python extensions

Applications pass trusted objects directly to Roplu. There is no plugin
discovery, registration step, or loading of code named in a record or config.
Both interfaces run in the caller's process with its permissions.

## Export a record with Exporter v1

Use `roplu.integrations.extensions.export_record(record, exporter)` to encode one snapshot.
For example, an application can keep one digest per line for later comparison.

```python
from roplu.integrations.extensions import export_record
from roplu.evidence.records import attempt_record


class DigestLine:
    api_version = 1
    name = "digest-line"

    def encode(self, record: dict) -> bytes:
        return (record["record_digest"] + "\n").encode("ascii")


def digest_line(db, attempt_id: str) -> bytes:
    return export_record(attempt_record(db, attempt_id), DigestLine())
```

The runtime-checkable `Exporter` protocol requires an integer `api_version`
equal to 1 (booleans and floats fail), a string `name` matching
`[A-Za-z0-9][A-Za-z0-9_.-]{0,63}` in full, and `encode(record: dict) -> bytes`.
The helper checks `roplu.evidence.records.verify_record`, validates the exporter, then
calls the encoder once with a deep copy. It accepts 1 through 1,048,576 bytes
inclusive. Invalid records, metadata, or results raise `ValueError`. Encoder
exceptions propagate without retry. The size check happens after encoding
and cannot bound the encoder's memory use.

Keep encoders free of I/O. The caller decides where the bytes go.
`roplu.integrations.exporters.JsonLinesExporter()` returns the complete canonical record
and a newline. `SummaryCsvExporter()` returns a header and one summary row.
A summary omits evidence needed for verification. Even a valid full record
can represent a held attempt. Verification checks internal consistency only.
It authenticates neither the producer nor the artifact bytes.

## Execute with Backend v1

`roplu.execution.backend.Backend` is a structural Python protocol. It has no version
attribute. The CLI admits only the local Docker backend for capability
dispatch and quota enforcement. Passing a backend to `roplu.execution.runner.submit`
in Python does not add a CLI provider.

| Member | Required behavior |
| --- | --- |
| `daemon_id: str` | Expose a stable nonempty engine identity. Reject engine changes. |
| `create(attempt_id, limits) -> str` | Create one stopped container bound to the attempt. Enforce CPU, memory and PID limits. Return its full 64-character lowercase hex ID. |
| `start(container_id, payload, timeout_s) -> None` | Attach once, send the input bytes and wait. Raise `TimeoutError` if execution exceeds the time limit. Never replay input. |
| `inspect(attempt_id, container_id) -> dict or None` | Verify the exact binding. A missing ID requests a unique lookup by attempt during recovery. Return `None` only for confirmed absence. |
| `stop(attempt_id, container_id) -> None` | Verify ownership and stop a running container. An exited container needs no action. |
| `remove(attempt_id, container_id) -> None` | Remove only the verified, exited container. The runner separately checks absence. |

The limits dictionary carries `cpus`, `memory_mb`, `pids`, and `timeout_s`.
Inspection returns `daemon_id`, `attempt_id`, `container_id`, `status`
(`created`, `running`, or `exited`) and integer `exit_code` in 0–255.
Return the worker's own code: 0 when the test run passed, 1 when it failed,
2 when it was killed or never started, and 124 at the worker's deadline. Never
substitute a code that the worker did not produce.
Only an exited observation supplies terminal evidence. Raise `RuntimeError`,
`OSError`, or `ValueError` for failed or ambiguous observations. Recovery
can inspect and clean up without starting the workload again. The runner
owns the attempt lifecycle and checks terminal evidence, artifact and
cleanup before releasing the slot. Neither interface approves a release.

## Result evidence

Unless a cancellation or the controller's own timeout decides first, the
runner accepts an exit code only together with the
[worker's own line](operations.md#what-an-exit-code-proves). To supply it,
pass the attempt ID to the worker as `ROPLU_ATTEMPT` and implement
`read_log(container_id) -> bytes`. Return exactly what the exited worker
wrote to stdout, or `b""` if its container never had a log. Raise if there
is a log that cannot be read now. The attempt then stays on hold and the
next reconciliation asks again. A backend without this operation still
releases its slots, but no test result can be confirmed and the outcome is
`UNKNOWN`.

## Withdrawal evidence

Backend v1 remains unchanged. The Docker recovery path also implements
`verify_created` and `discard_created`. A backend without both operations
cannot withdraw a created container. Exporters should accept the additive
WITHDRAWN event and a CANCELLED receipt with `non_execution` in place of
an exit code. A pre-dispatch withdrawal carries null cleanup. Verify the
complete [record](execution-v1.schema.json) before interpreting either form.
