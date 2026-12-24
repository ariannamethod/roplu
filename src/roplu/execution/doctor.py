"""Read-only local Docker diagnostics, with bounded probes and safe findings.

The report describes setup prerequisites. It neither opens the controller
database nor establishes admission, execution, cleanup or a workload outcome.
"""

from collections.abc import Callable
from typing import Any

from roplu.execution.docker import Docker
from roplu.execution.preflight import EndpointError, PreflightError, PreflightTimeout
from roplu.state.config import IMAGE

_CHECKS = (
    ("docker_cli", "Docker CLI is available."),
    ("docker_endpoint", "Selected endpoint is a local Unix socket."),
    ("docker_engine", "Local Docker engine identity was confirmed."),
    ("worker_image", "Pinned worker image has a supported Linux architecture."),
)

# Only these fixed messages enter the report. Engine responses, exception text,
# paths, environment values, context names and daemon IDs are never included.
_ISSUES = {
    "docker_cli_missing": (
        "docker_cli",
        "FAIL",
        "Docker CLI was not found on PATH.",
        "Install the Docker CLI and rerun doctor from the same operator shell.",
    ),
    "docker_context_unavailable": (
        "docker_endpoint",
        "UNKNOWN",
        "The selected Docker context could not be inspected.",
        "Check docker context show and docker context inspect locally, then rerun doctor.",
    ),
    "docker_endpoint_unsupported": (
        "docker_endpoint",
        "FAIL",
        "The selected endpoint is not a supported local Unix socket.",
        "Select a local Unix-socket Docker context. TCP and SSH endpoints are unsupported.",
    ),
    "docker_socket_unavailable": (
        "docker_endpoint",
        "UNKNOWN",
        "The selected local Docker socket could not be confirmed.",
        "Start or restore access to the selected local Docker Engine, then rerun doctor.",
    ),
    "docker_engine_unavailable": (
        "docker_engine",
        "UNKNOWN",
        "The local Docker engine did not provide a usable observation.",
        "Check docker info locally and restore access to the same engine before retrying.",
    ),
    "docker_engine_identity_unverified": (
        "docker_engine",
        "UNKNOWN",
        "The local Docker engine identity or release could not be confirmed.",
        "Check docker info locally and restore access to the same engine before retrying.",
    ),
    "docker_engine_version_unverified": (
        "docker_engine",
        "UNKNOWN",
        "Docker Engine reports a release that Roplu does not recognize.",
        "Use a released Docker Engine other than 24.0.0 to 24.0.2, then rerun doctor.",
    ),
    "docker_engine_version_unsupported": (
        "docker_engine",
        "FAIL",
        "This Docker Engine release can report a crashed test as passed.",
        "Settle pending attempts, upgrade Docker Engine to 24.0.3 or later, then rerun doctor.",
    ),
    "docker_engine_changed": (
        "docker_engine",
        "FAIL",
        "Docker engine identity changed during the check.",
        "Restore the original engine. Inspect pending attempts before submitting any work.",
    ),
    "worker_image_unverified": (
        "worker_image",
        "UNKNOWN",
        "The pinned worker image could not be verified in the local cache.",
        "Check the pinned image on the same engine. Follow the image-cache steps in docs/install.md.",
    ),
    "worker_image_platform_unsupported": (
        "worker_image",
        "FAIL",
        "The pinned worker image did not report Linux ARM64 or AMD64.",
        "Use the supported pinned Linux worker image described in docs/install.md.",
    ),
}


def explain(code: str) -> str:
    """Say in fixed words what a failed preflight found and what to do next."""
    problem = _ISSUES.get(code)
    if problem is None:
        return "Preflight did not complete. Run doctor for details."
    return f"{problem[2]} {problem[3]}"


def _checks(code: str | None) -> list[dict[str, Any]]:
    problem = _ISSUES.get(code or "")
    rows: list[dict[str, Any]] = []
    blocked = False
    for name, message in _CHECKS:
        row: dict[str, Any] = {
            "name": name,
            "status": "PASS",
            "code": "ok",
            "message": message,
            "next_step": None,
        }
        if code is not None and problem is None:
            row.update(
                status="UNKNOWN",
                code="preflight_unverified",
                message="Preflight did not produce a complete diagnostic observation.",
                next_step="Check local Docker setup and rerun doctor.",
            )
        elif blocked:
            row.update(
                status="SKIP",
                code="dependency_unverified",
                message="No usable result because an earlier prerequisite was not confirmed.",
            )
        elif problem is not None and name == problem[0]:
            row.update(
                status=problem[1], code=code, message=problem[2], next_step=problem[3]
            )
            blocked = True
        rows.append(row)
    return rows


def inspect(factory: Callable[[], Docker] = Docker) -> dict[str, Any]:
    """Reuse execution preflight without opening state or mutating Docker.

    A failed image inspection is unverified, not proof that the cache is empty.
    The original successful doctor keys remain available in the additive report.
    """
    platform: str | None = None
    code: str | None = None
    try:
        platform = factory().preflight()
        if platform not in {"linux/arm64", "linux/amd64"}:
            raise PreflightError(
                "worker_image_platform_unsupported", "unsupported worker image"
            )
    except (PreflightError, EndpointError, PreflightTimeout) as exc:
        code = exc.code
        platform = None
    except (OSError, RuntimeError, ValueError):
        code = "preflight_unverified"
        platform = None
    return {
        "schema": "roplu.doctor.v1",
        "backend": "docker",
        "image": IMAGE,
        "platform": platform,
        "ready": code is None,
        "checks": _checks(code),
    }
