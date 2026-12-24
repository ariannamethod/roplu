# Optional local worker image

The host CLI starts the pinned Node image directly and passes the bundled
[worker](../src/roplu/worker.cjs) to `node -e`. It manages timeouts, SQLite
records and cleanup on the host. The optional image below packages the same
script for a standalone smoke test. Building it leaves the CLI configuration
and existing image tags unchanged.

## Deadlines and recovery

The host limits the attached Docker command to `timeout_s`. At creation it
also sets `ROPLU_TIMEOUT_S` explicitly to the configured integer (1–3600
seconds). The standalone worker defaults to 30 seconds. The test runner
gets an empty environment.

The host also sets `ROPLU_ATTEMPT` to the attempt ID. The worker then writes
[one line with its result](operations.md#what-an-exit-code-proves) to stdout
before it exits. If stdout takes no data for a second, the worker exits with
the same code and without the line. Without that variable it writes nothing.

The worker starts its own timer before reading stdin. Waiting for EOF and
running all tests share one budget. When the timer expires, the worker exits
with 124 if a test file had started, or with 2 if none had. A result that the
worker had already chosen stands, even if a full log still delays its exit.
The timer also ends a container whose controller disappeared. Reconciliation
then records `CANCELLED` if a cancellation was requested, `TIMEOUT` if the
controller had stored its own timeout or the worker's line confirms the 124,
or else `UNKNOWN`. In the required private PID namespace, Docker's init exits
with the worker and the container stops.
Run the worker only in a container with this isolation.

Elapsed time alone never releases a slot. After lost contact, keep the
attempt on hold until reconciliation verifies the exact container's exit,
records the result and confirms removal. See [recovery](architecture.md#reservation-and-recovery).

## Prepare the local cache

Use a local Linux Docker engine (ARM64 or AMD64) and its built-in BuildKit
builder. From the repository root, check the base image before building.

```sh
docker image inspect --format '{{.Os}}/{{.Architecture}}' node@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
```

If the image is absent, cache it manually while online, then repeat the
check. Stop unless it reports `linux/arm64` or `linux/amd64`.

```sh
docker pull node@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
```

## Build and check one fixture

Use a clean checkout and keep the [Dockerfile](../deployment/worker.Dockerfile)
next to its [context filter](../deployment/worker.Dockerfile.dockerignore).
The filter admits only the script, LICENSE and NOTICE as copy inputs.
The build has no install steps. Run this block offline with the cached base.
The quiet build returns a local image ID. Nothing is tagged or pushed.

```sh
(
  set -eu
  image=$(docker build --network=none --pull=false -f deployment/worker.Dockerfile --quiet .)
  printf '%s\n' '{"sum.test.cjs":"require(\"node:assert/strict\").equal(2 + 2, 4)"}' |
    docker run --rm --pull=never --restart=no --network=none --ipc=private \
      --read-only --user=1000:1000 --cap-drop=ALL --security-opt=no-new-privileges \
      --tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777 --workdir=/tmp \
      --log-driver=none --interactive --init --memory=128m --memory-swap=128m \
      --cpus=0.5 --pids-limit=48 "$image"
)
```

Expect a silent exit with status 0. A nonzero status means the check failed.
The worker reads one UTF-8 JSON object from stdin at EOF, up to 256 KiB.
It maps 1–32 top-level `.cjs` names to source strings and requires at least
one `.test.cjs`. Node runs test files serially in a temporary directory and
discards their output. It preloads a short script into each test file's process,
which tells the worker that the file started.

Use only the fixed fixture here. This standalone command bypasses the
controller's deadline, slot accounting and recovery. For workloads use the
host CLI. Never mount the Docker socket, a project or the state directory
inside a worker.
