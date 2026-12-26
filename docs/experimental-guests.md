# Experimental macOS guest bridge

This opt-in adapter invokes a local `macos-run` dispatcher once per attempt.
It targets a disposable x86_64 macOS guest under QEMU TCG on a Linux host.
**Live guest boot, Xcode, UI tests and parallel throughput remain unverified.**
The adapter tests use local subprocesses and synthetic records.

Apple's license allows macOS only on Apple-branded computers. Its permission for
virtual machines covers only such computers that already run macOS. Check the
license of your macOS version before you prepare a guest.

The harness owns the VM slot and teardown. This bridge reads its protocol v1
evidence into a separate `roplu.experimental.guest.v1` receipt. It leaves
Docker Backend v1, Roplu's reservation database and the scheduler unchanged.
It never releases capacity or fabricates a container ID.

## Run a reviewed commit

Supply an existing dispatcher executable, a trusted config file and a private
parent directory on local disk. Use absolute, canonical paths. Configure the
guest image, limits, SSH trust and the exact clone URL in the harness ahead
of time. The adapter installs no tools and downloads no images. Git checkout
inside the guest needs repository access. Use reviewed code only and keep
secrets out of URLs, logs and artifact files.

From the Roplu source tree, set `HARNESS`, `CONFIG`, `ATTEMPTS`, `REPO` and
`COMMIT` to those inputs. Use a new attempt name for each intentional run.
The example assumes the repository includes `ci/check.sh`, which writes
at least one regular file under `reports`.

```sh
umask 077
attempt="$ATTEMPTS/check-001"
PYTHONPATH=src python3 tools/run_experimental_guest.py run \
  --attempt "$attempt" --harness "$HARNESS" --config "$CONFIG" \
  --repo "$REPO" --ref "$COMMIT" --script ci/check.sh \
  --artifact reports --timeout 600 --deadline 3600
```

If the harness uses a release symlink, resolve the executable to its physical
path first. For the default installation on Linux, set
`HARNESS="$(realpath "$HOME/macos-runner-harness/bin/macos-run")"` and
`CONFIG="$HOME/macos-runner-harness/config/config.env"` before running the
example. The config must include `MACOS_RUN_ALLOWED_REPOS` with
the exact URL. Prefer a full commit SHA. The guest verifies that a 7–40
character hex prefix identifies one commit. Paths are repository-relative,
without spaces, traversal or links. Repeat `--artifact` to collect multiple
paths. A future UI job can select `ci/ui.sh` and a reports directory once
the image has an appropriate graphical session, tools and permissions.
The adapter makes no changes to guest permissions or login settings.

The test timeout covers the script only. Allow time for boot, checkout,
result transfer and teardown in the outer deadline. Expiry requests dispatcher
termination, followed by a bounded grace period. The guardian owns guest cleanup.
Each attempt uses an exclusive directory. Reusing the same path fails before a
second dispatch. A different path starts a new attempt.

## Recover after interruption

```sh
PYTHONPATH=src python3 tools/run_experimental_guest.py recover --attempt "$attempt"
```

Recovery rechecks local evidence without launching a process or replaying tests.
Keep the entire attempt directory. The adapter stores the request before dispatch,
redirects harness results to `results/<run-id>/`, and records the supervisor
outcome and receipt when the caller stays connected. An interrupted caller can
recover from complete dispatcher, worker, doctor and VM guardian evidence even
if the supervisor record was never written.

| Receipt | Interpretation |
| --- | --- |
| `ok`, `held=false` | Test exited zero, requested outputs are present and cleanup was confirmed. |
| `test_failed`, `held=false` | Test exited nonzero. Its exit code is preserved, including 124. |
| `timeout`, `held=false` | Guest watchdog expired. The reported code is 124 and the test exit code is null. |
| `held=true` | Inspect the original attempt. A cancellation, outer deadline, infrastructure failure, live writer, missing evidence or inconsistent cleanup prevents confirmation. |

A confirmed receipt requires matching request identity, full SHA, live Darwin
facts, host and guest checks, regular output files, declared artifact sizes and
a completed guardian report. Check the JSON status even when the process exits
zero. These checks assume a trusted controller and local files. They cannot
authenticate a forged record. The caller owns retention of these per-attempt
logs and artifacts.

## Run the included diagnostics

Use a reviewed Roplu checkout whose commit is available from the URL below.
Allow that exact URL in `MACOS_RUN_ALLOWED_REPOS`. Set `HARNESS` and `CONFIG`
as above on the Linux dispatcher. Each command starts a separate attempt.
Run them individually and inspect each receipt before continuing.

```sh
umask 077
REPO=https://github.com/sipyourdrink-ltd/roplu.git
COMMIT=$(git rev-parse HEAD)
ATTEMPTS=$(mktemp -d "$HOME/roplu-guest.XXXXXXXX")
diagnose_guest() {
  fixture=$1
  shift
  PYTHONPATH=src python3 tools/run_experimental_guest.py run \
    --attempt "$ATTEMPTS/$fixture" --harness "$HARNESS" --config "$CONFIG" \
    --repo "$REPO" --ref "$COMMIT" --script "examples/experimental-guest/$fixture.sh" \
    --deadline 3600 "$@"
}

diagnose_guest smoke --timeout 60 --artifact smoke-output
diagnose_guest fail --timeout 60
diagnose_guest timeout --timeout 2
```

| Fixture | Expected receipt | Check |
| --- | --- | --- |
| `smoke` | `ok`, exit 0 | `smoke-output/facts.txt` records Darwin, tool versions and the full commit SHA. Xcode is optional. |
| `fail` | `test_failed`, exit 42 | Both stdout and stderr contain the intentional failure message. |
| `timeout` | `timeout`, exit 124 | The test exit code is null. The fixture leaves a child ignoring TERM for the watchdog to stop. |

All three require `held=false`, `cleanup_confirmed=true` and a `resolved_sha`
matching `COMMIT`. These are expected results. Live macOS execution remains unverified.
