# Run two capacity tests on one local slot

The [sample workload](../examples/workload/capacity.test.cjs) checks that only
free slots count and an empty inventory has zero capacity. Follow one attempt
from registration through container removal, then inspect its saved result.

## Install a fresh controller

Start in the root of a trusted checkout on local disk. Use one POSIX shell
throughout. You need Python 3.12+ with SQLite, venv and ensurepip, uv 0.14.0,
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

Save the record and exact artifact bytes privately. Keep the attempt ID from
the original run separately. `artifact --output` refuses an existing filename.
The file-only verifier checks the record's digest, event history and attempt
ID, then compares the artifact's size and SHA-256. It opens no state directory
or Docker connection. These commands use the source build installed above.

```sh
demo_cli --json attempt "$id" > "$root/record.json"
demo_cli artifact "$id" --output "$root/artifact.json"
"$root/controller/bin/roplu" --json verify-record "$root/record.json" \
  --attempt-id "$id" --artifact "$root/artifact.json"
```

Expect `valid: true`, the ID and two digests, `phase: RELEASED` and
`outcome: SUCCEEDED` for this example. A consistent failed or held run also
verifies; inspect its phase and outcome separately. Verification authenticates
neither the producer nor task acceptance. Each input must be a regular file
of at most 1 MiB. Records without an artifact require omitting `--artifact`;
records that describe an artifact require its exact bytes. The compact
artifact contains the outcome and exit code; the worker discards raw test
output. The default `artifact ID` JSON display remains available but its
formatting and newline are not the exported artifact bytes.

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
