# Install Roplu on one host

Use a trusted operator account on a POSIX host with Python 3.12+ as
`python3`, including SQLite, venv and ensurepip. Keep the environment and
persistent SQLite state in separate private directories on local disk.
Use a local Docker Engine with a Unix socket, the Docker CLI and Linux
ARM64 workers for this walkthrough. Docker Engine 24.0.0 to 24.0.2 is refused
because it can [report a crashed test as passed](operations.md#what-an-exit-code-proves).
Only the host controller uses Docker.
Each attempt creates a short-lived worker. No daemon installation, shell
profile edits or Docker socket mounts are needed.

## Build and install offline

From a trusted checkout with uv 0.14.0 already installed and the build
backend cached (or omit `--offline` on the first uv build), run the following
in one shell. The checkout must be on a local filesystem. Choose a new
directory for this walkthrough.

```sh
set -eu
umask 077
uv --version
root="$PWD/.roplu-demo"
mkdir "$root"
uv build --offline --out-dir "$root/dist"
wheel="$root/dist/roplu-$(uv version --short)-py3-none-any.whl"
digest=$(python3 -I -c 'import hashlib, pathlib, sys
print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$wheel")
sh deployment/install.sh "$wheel" "$digest" "$root/controller"
cli="$root/controller/bin/roplu"
state="$root/state"
"$cli" --home "$state" validate
"$cli" --home "$state" --json status
```

The local digest records the build you just made. For a transferred wheel,
supply its expected SHA-256 from a trusted build record. The installer
checks the exact wheel before creating the environment. It rejects existing
destinations and runs pip offline without dependencies. It checks imports,
the CLI version and a loopback `/healthz` request against temporary state.
The first `status` initializes persistent state and should report zero slots.

## Run the included test

Confirm that the Docker context points to your local engine. Inspect its cache.

```sh
image=node@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image" || echo 'Check Docker access and cache'
```

If the image is absent, manually run `docker pull "$image"` with registry
access, then repeat the inspection. Roplu never pulls automatically.

```sh
"$cli" --home "$state" doctor
"$cli" --home "$state" --json demo
"$cli" --home "$state" --json status
```

Expect `SUCCEEDED`, phase `RELEASED` and one free slot. If interrupted or
held, run `"$cli" --home "$state" pending`, restore local Docker access and
use `"$cli" --home "$state" reconcile ID` with the reported attempt ID.
Keep the state until every attempt is released.

On first use, `demo` registers `worker-1` and `slot-1` when it reserves the
slot. Repeating `demo` preserves the worker's last heartbeat. If the worker
is lost or its heartbeat has expired, check its health before running
`"$cli" --home "$state" heartbeat worker-1`. Review any
[held attempts](operations.md) separately.

## Remove this demo

Stop any local dashboard and controller commands. Verify that all attempts
are released and that you can discard the demo history and artifacts. From
the same checkout, remove only the directories created above. Keep
`state` to retain the demo history or `dist` to keep the build artifacts.
Run the final `rmdir` only after removing all three directories.

```sh
rm -rf "$PWD/.roplu-demo/controller"
rm -rf "$PWD/.roplu-demo/state"
rm -rf "$PWD/.roplu-demo/dist"
rmdir "$PWD/.roplu-demo"
```
