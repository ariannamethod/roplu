# Run two capacity tests on one local slot

The [sample workload](../examples/workload/capacity.test.cjs) checks that only
free slots count and an empty inventory has zero capacity. Follow one attempt
from registration through container removal, then inspect its saved result.

## Install a fresh controller

Start in the root of a trusted checkout on local disk. Use one POSIX shell
throughout. You need Python 3.12+ with SQLite, venv and ensurepip, uv 0.11.3,
and a local Docker Engine accessible through the Docker CLI over a Unix socket.
Cache the [pinned Node image](install.md#run-the-included-test) first.
The following [offline install](install.md#build-and-install-offline) uses
a new directory each time. Stop if any command fails.

```sh
set -eu
umask 077
mkdir -p "$PWD/.roplu-demo"
root=$(mktemp -d "$PWD/.roplu-demo/run.XXXXXXXX")
printf 'Keep this directory: %s\n' "$root"
uv build --offline --wheel --out-dir "$root/dist"
wheel="$root/dist/roplu-$(uv version --short)-py3-none-any.whl"
digest=$(python3 -I -c 'import hashlib, pathlib, sys
print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$wheel")
sh deployment/install.sh "$wheel" "$digest" "$root/controller"
py="$root/controller/bin/python"
demo_cli() { "$root/controller/bin/roplu" --home "$root/state" "$@"; }
demo_cli doctor
demo_cli status
```

Expect zero slots. The digest identifies the wheel you just built locally.
For a transferred wheel, use the expected digest from a trusted build.

## Register and run

Register one worker and slot on node `local`. Send a fresh heartbeat just
before admission. The container receives the two top-level CommonJS files
over stdin and runs `node --test` without network access or host mounts.

```sh
demo_cli register local worker slot
demo_cli heartbeat worker
demo_cli --json run slot "examples/workload" --task test-capacity > "$root/run.json"
id=$("$py" -I -c 'import json, sys; print(json.load(sys.stdin)["id"])' < "$root/run.json")
demo_cli status
demo_cli events
```

Match the attempt ID to `test-capacity`. Expect `SUCCEEDED` for the tests,
`RELEASED` for the reservation and one free slot. A passing test alone
cannot release a slot. Roplu also checks the result and container removal.

## Verify the record and artifact

Save both CLI responses privately. The `artifact` command verifies the stored
bytes before printing JSON. Check the record's digest and event history,
then compare the original artifact bytes with the recorded size and SHA-256.
Hashing the CLI output would include its formatting and trailing newline.

```sh
demo_cli --json attempt "$id" > "$root/record.json"
demo_cli --json artifact "$id" > "$root/result.json"
"$py" -I - "$root" "$id" <<'PY'
import hashlib, json, sys
from pathlib import Path
from roplu.evidence.artifacts import read_bytes
from roplu.state.db import Database
from roplu.evidence.records import verify_record

root, key = Path(sys.argv[1]), sys.argv[2]
record = json.loads((root / "record.json").read_bytes())
assert verify_record(record) and record["attempt"]["id"] == key
assert record["release"]["released"] and record["attempt"]["cleanup"]["absent"]
body = read_bytes(Database(root / "state"), key)
assert len(body) == record["artifact"]["size"]
assert "sha256:" + hashlib.sha256(body).hexdigest() == record["artifact"]["digest"]
result = json.loads(body)
assert result == json.loads((root / "result.json").read_bytes())
assert result["attempt_id"] == key and result["task_id"] == "test-capacity"
assert result["outcome"] == "SUCCEEDED" and result["exit_code"] == 0
print(key, record["record_digest"], record["artifact"]["digest"])
PY
```

Expect the ID and two digests. They check consistency, without authenticating
the producer. The compact result contains the outcome and exit code. The
worker discards raw test output.

## Inspect the API and dashboard

Only start the read-only server on a [trusted host](operator-access.md).
Any local process that can reach its port can read the records and artifacts.

```sh
demo_cli serve --port 0
```

Open the printed loopback URL on this host. Keep the assigned port.

1. In **Overview**, check for one free slot and zero holds. Under **Attempts**,
   search for `test-capacity` and select its name. Check **Cleanup receipt**
   and **Artifact** for confirmed absence and verification.
2. Open **Execution record (JSON)** to read `/api/v1/attempts/<id>`.
   Compare `record_digest` and `artifact.digest` with the values above.
   **Download artifact** returns the original bytes at `/api/v1/artifacts/<id>`.
3. On the same origin, open `/api/v1/status` and check `capacity.free` is 1
   and `counts.active` is 0. The worker heartbeat can expire after 120 seconds
   without changing the completed attempt.

## Stop and check cleanup

Press **Ctrl+C** in the serving terminal, then run the following.

```sh
demo_cli pending
demo_cli resources
```

Expect `No pending.` and a `FREE` slot. Keep the printed directory, including
its SQLite state and evidence. Roplu already removed the stopped container.

If the shell exited early, set `root` to the printed directory in a new
shell and paste the `demo_cli()` definition again. For an interruption or
`HOLD`, check `demo_cli pending` before starting more work. Restore access
to the same Docker Engine and use `demo_cli reconcile ID` with the reported
attempt ID. Reconciliation checks existing work without rerunning tests.
Preserve the state if cleanup remains unconfirmed.
