# Roplu 0.4.0 offline kit

Install the controller on one trusted Mac or Linux host. Use a normal account,
Python 3.12+ with SQLite, venv and ensurepip, and a local disk with file locks.
Installation and its self-test run offline without Docker. Keep the original
ZIP, its trusted digest and the extracted kit for maintenance.

The kit installs the controller. For the optional three-cloud recovery
exercise use the full source archive and open `docs/guest-agent.md`.
The kit does not include the Bernstein helper, cloud clients or model files.

[Verify](#verify) · [Install](#install) · [Run a test](#run-a-test) ·
[Back up](#back-up) · [Uninstall](#uninstall) · [Recover](#recover)

## Verify

For the published [0.2.0 release](https://github.com/sipyourdrink-ltd/roplu/releases/tag/v0.2.0),
follow the [0.2.0 kit guide](https://github.com/sipyourdrink-ltd/roplu/blob/v0.2.0/docs/kit.md).

For this 0.4.0 kit, use a successful [CI run](https://github.com/sipyourdrink-ltd/roplu/actions/workflows/ci.yml)
for the exact source commit you intend to install. In its `roplu-distributions-<commit-sha>`
artifact, find `roplu-0.4.0-kit.zip` and the **outer** `SHA256SUMS` under `kit/`.
Save those two files in a new directory and open a terminal there. On macOS
or Linux, use Python 3.12+ to check the exact entry before extracting the kit.

```sh
python3 -I - <<'PY'
import hashlib
from pathlib import Path

kit = Path("roplu-0.4.0-kit.zip")
lines = Path("SHA256SUMS").read_text(encoding="ascii").splitlines()
entries = [line for line in lines if line.split()[-1:] == [kit.name]]
with kit.open("rb") as stream:
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
if entries != [f"{digest}  {kit.name}"]:
    raise SystemExit("Stop. Missing, duplicate or incorrect kit checksum.")
print(f"{kit.name}: OK")
print(digest)
PY
```

Expect `roplu-0.4.0-kit.zip: OK`. Compare the printed SHA-256 with the
digest obtained independently from your trusted release record. A checksum
from the same download only checks consistency. Stop on any error, mismatch
or unexpected filename. After both checks, extract into an unused directory
and check the payload.

```sh
unzip roplu-0.4.0-kit.zip
cd roplu-0.4.0-kit
./roplu-kit verify
```

Expect the wheel name and SHA-256. The launcher checks the wheel, examples,
instructions and license files against the internal manifest and a digest
embedded at build time. It repeats the check before each operation. If an
extractor lost executable permissions, use `sh ./roplu-kit verify` and the
same `sh` prefix below. Respect macOS warnings about untrusted downloads.

## Install

On macOS open `Roplu.command` or run `./Roplu.command` in Terminal. On Linux
run `./roplu-kit install`. Run only one installer. The default location is
`$HOME/.roplu-preview`. To choose a different location use
`./roplu-kit --root /absolute/new/path install`, supply the same option for
every subsequent action and adjust ROOT below. Use an existing trusted
parent and a new directory outside the extracted kit. Avoid links.

```sh
ROOT="$HOME/.roplu-preview"
STATE="$ROOT/state"
CLI="$ROOT/app/bin/roplu"
ADMIN="$ROOT/app/bin/roplu-admin"
./roplu-kit status
```

The installer creates an isolated environment in `app`, checks the installed
CLI against the new SQLite database and records the managed files. Expect
`self-test passed`, the paths, version 0.4.0 and zero slots and attempts.
Keep state, backups and the installation receipt private. Always pass
`--home "$STATE"` when using the CLI. The example TOML has another default.

If setup stops, check the Python components and permissions. The launcher
refuses overwrites, including partial installs. Preserve the original
directory. Inspect any history there before choosing another destination.
Never retry unresolved work using a fresh database.

## Run a test

For this optional step, use a trusted local Docker Engine over a Unix
socket and a Linux container runtime. Check the cached image first.

```sh
image=node@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
docker image inspect --format '{{.Os}}/{{.Architecture}} {{.Id}}' "$image"
```

Apple Silicon with Docker Desktop normally uses `linux/arm64`. Debian AMD64
under QEMU uses `linux/amd64` on its own engine. The kit includes no VM,
engine or image layers. If the image is missing, check the Docker context
and registry access. The following **manual download** needs network access.
Use the matching platform and inspect again.

```sh
platform=linux/arm64   # use linux/amd64 on the Debian AMD64 host
docker pull --platform "$platform" "$image"
docker image inspect --format '{{.Os}}/{{.Architecture}} {{.Id}}' "$image"
```

The controller never pulls an image. After successful inspection, run one
test. Keep the same shell, state and engine.

```sh
"$CLI" --home "$STATE" doctor
"$CLI" --home "$STATE" --json demo
"$CLI" --home "$STATE" --json status
```

Expect `SUCCEEDED`, `RELEASED` and one free slot. A failing test can also
release its slot after confirmed cleanup. After a disconnect, start with
`"$CLI" --home "$STATE" pending`. Inspect the original attempt using
`"$CLI" --home "$STATE" --json attempt ID` with its full ID. For an
interrupted run restore access to the same engine and use
`"$CLI" --home "$STATE" reconcile ID` when advised. Keep unresolved holds.
Do not submit the test again based on silence.

## Back up

Stop the dashboard, controller commands and other writers. Check pending
work first. Run `./roplu-kit backup`. Active and held attempts block this
operation. An idle backup drains admissions, creates a new private SQLite
snapshot under `$ROOT/backups`, then tests restoration in a temporary home.
Save the printed `sha256:…` digest independently and keep a separate private
copy of the snapshot. The companion `.sha256` file helps check local copies.
After acceptance, run `"$ADMIN" --home "$STATE" resume` to enable new work.

## Uninstall

Stop all local services and writers yourself. The kit checks reservations
and locks but cannot detect every process reading an idle database.
Run `./roplu-kit uninstall` from the same verified kit. It makes and verifies
a new backup, rechecks the drained state and installation receipt and
removes only the managed `app` directory. Expect the verified digest and
retained state path. State remains drained. Backups, the receipt, original
kit and Docker cache remain available.

If blocked, preserve the directory and check `pending`, open processes,
permissions and the exact kit version. Added files, changed app contents
and replaced directories prevent automatic removal. Do not edit the
receipt. If maintenance stopped after draining, check the live status
before deciding whether to resume.

## Recover

Prefer the retained live state. Install the same reviewed kit in a separate
unused location with `--root`. Use its `app/bin/roplu` with the original
`--home "$STATE"`. Verify the latest records and Docker cleanup before
enabling admissions. Kit commands in the new installation target its own
state, so use explicit CLI paths for the original database.

For disaster recovery only, set ADMIN to the newly installed
`app/bin/roplu-admin`, BACKUP to the saved snapshot, DIGEST to the separately
trusted `sha256:…` and NEW_STATE to a fresh absolute path.

```sh
"$ADMIN" --home "$NEW_STATE" restore "$BACKUP" "$DIGEST"
```

A successful restore remains drained. Account for all activity since the
snapshot before resuming. Never run two controllers against diverging copies.
