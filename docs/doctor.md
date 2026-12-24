# Diagnose local Docker setup

Run `doctor` before the first test or when local Docker preflight fails. It
checks the Docker CLI, selected local endpoint, engine identity and pinned
worker image. Each finding includes a specific next step.

Use the CLI and state path from your [installation](install.md). Run these
commands separately:

```sh
"$CLI" --home "$STATE" doctor
"$CLI" --home "$STATE" --json doctor
```

Doctor reads local Docker metadata only. It does not create a state directory,
open the controller database, change Docker contexts, pull an image, create a
container or alter a reservation. The probes use the same endpoint selection,
identity checks and exact image pins as execution preflight. The existing
offline AMD64 image fallback remains supported.

## Read the findings

| Check | What a passing result confirms |
| --- | --- |
| `docker_cli` | A Docker executable was found on `PATH`. |
| `docker_endpoint` | The selected endpoint is a local Unix socket. |
| `docker_engine` | The selected engine supplied the expected identity during preflight. It reported a recognized release, and not one that can report a crashed test as passed. |
| `worker_image` | The exact cached worker image reported Linux ARM64 or AMD64. |

`PASS` records a confirmed prerequisite. `FAIL` records a known blocker, such
as an unsupported remote endpoint. `UNKNOWN` means the observation could not
be confirmed. `SKIP` means no usable result is reported because an earlier
prerequisite was not confirmed. Preflight confirms the same engine identity
before and after reading the cached image metadata. A changed identity
invalidates the image finding. An unavailable identity makes the engine
check `UNKNOWN`.

An image inspection error does **not** establish that the image is absent.
It can also mean that Docker became unavailable or the inspection failed.
Doctor reports `worker_image_unverified` and leaves the cause unresolved.
It does not automatically fetch or repair anything.

| Finding code | Next action |
| --- | --- |
| `docker_cli_missing` | Install the Docker CLI and rerun from the same operator shell. |
| `docker_context_unavailable` | Inspect `docker context show` and `docker context inspect` locally. |
| `docker_endpoint_unsupported` | Select a local Unix-socket context; TCP and SSH endpoints are unsupported. |
| `docker_socket_unavailable` | Start or restore access to the selected local Docker Engine. |
| `docker_engine_unavailable` | Check `docker info` locally and restore access to the same engine. |
| `docker_engine_identity_unverified` | Check the engine identity and release locally before continuing. |
| `docker_engine_version_unverified` | Use a released Docker Engine other than 24.0.0 to 24.0.2. Roplu cannot tell whether an unrecognized release misreports a crash. That includes 24.0.3 with a suffix such as `-rc.1` or `-1`, which can be a build from before the fix. |
| `docker_engine_version_unsupported` | Settle pending attempts, then upgrade Docker Engine to 24.0.3 or later. Releases 24.0.0 to 24.0.2 can [report a crashed test as passed](operations.md#what-an-exit-code-proves). |
| `docker_engine_changed` | Restore the original engine and inspect pending work before submitting again. |
| `worker_image_unverified` | Inspect the pinned image on the same engine; follow the [image-cache steps](install.md#run-the-included-test). |
| `worker_image_platform_unsupported` | Use the supported pinned Linux worker image from the installation guide. |
| `preflight_unverified` | An unclassified failure prevented a complete report; check local setup and rerun doctor. |

Doctor omits endpoint URLs, context names, local paths, environment values,
daemon IDs and raw Docker responses. Commands you run separately, such as
`docker context inspect`, can contain private information; inspect their
output locally.

## JSON and exit status

`--json doctor` emits one `roplu.doctor.v1` report on standard output for both
successful and unsuccessful diagnostic checks. This is additive to the
previous successful response: `backend`, `image` and `platform` retain their
meanings. Diagnostic failure now provides the report on standard output
instead of a generic error on standard error.

| Field | Type and meaning |
| --- | --- |
| `schema` | The string `roplu.doctor.v1`. |
| `backend` | The string `docker`. |
| `image` | The pinned worker image reference. |
| `platform` | `linux/arm64` or `linux/amd64` on success; `null` otherwise. |
| `ready` | Boolean; true only when every prerequisite passes. |
| `checks` | Ordered findings for the four checks above. Each contains `name`, `status`, `code`, `message` and nullable `next_step`. |

A failed image check includes this finding:

```json
{
  "name": "worker_image",
  "status": "UNKNOWN",
  "code": "worker_image_unverified",
  "message": "The pinned worker image could not be verified in the local cache.",
  "next_step": "Check the pinned image on the same engine. Follow the image-cache steps in docs/install.md."
}
```

Exit **0** means local Docker preflight passed. Exit **3** means a prerequisite
failed or remains unconfirmed; inspect the report before continuing. Invalid
configuration or arguments retain exit **2** and the ordinary CLI error path.
An interruption can exit without a completed diagnostic report.

The check makes at most six Docker CLI calls, each with the existing ten-second
timeout. It never retries a timed-out probe. The optional second image
inspection checks only the exact offline AMD64 image configuration.

## Continue after a passing check

A passing doctor result does not confirm an eligible slot, worker heartbeat,
successful workload or completed cleanup. For an existing controller, inspect
`advice` and `pending` using the **same** state and configuration. Follow the
[operations guide](operations.md) for the original attempt if work is pending.
Doctor leaves `UNKNOWN` outcomes, holds and cleanup evidence unchanged.

For first use, continue with the registration and test steps in the
[installation guide](install.md#run-the-included-test). Doctor does not replace
the actual test or its verified execution record.
