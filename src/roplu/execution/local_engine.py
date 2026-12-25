"""Bounded Docker CLI transport restricted to a local engine."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from roplu.execution.preflight import EndpointError, PreflightError, PreflightTimeout

# A release number, then perhaps a suffix as in 20.10.24+dfsg1 or 24.0.3-rc.1.
_RELEASE = re.compile(
    r"([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})([-+~][0-9A-Za-z][0-9A-Za-z.+~-]*)?"
)
# From the first release until the second, an engine restores a container after a
# crash with exit code 0, so a test that never finished looks like a pass
# (moby/moby#45801).
_BROKEN, _FIXED = (24, 0, 0), (24, 0, 3)


def _misreports_crash(version: str) -> bool | None:
    """Return None if the version does not tell."""
    found = _RELEASE.fullmatch(version)
    if found is None:
        return None
    major, minor, patch, suffix = found.groups()
    release = int(major), int(minor), int(patch)
    if release == _FIXED and suffix and not suffix.startswith("+"):
        # Possibly a preview from before the fix. Any other number decides alone.
        return None
    return _BROKEN <= release < _FIXED


class LocalEngine:
    """Pin the resolved Unix endpoint instead of following later context changes."""

    def __init__(self) -> None:
        tool = shutil.which("docker")
        if not tool:
            raise PreflightError("docker_cli_missing", "docker CLI not found")
        self._cli = [tool]
        self._env = {
            key: os.environ[key]
            for key in ("HOME", "PATH", "DOCKER_CONFIG")
            if key in os.environ
        }
        override = os.environ.get("DOCKER_CONTEXT")
        host = os.environ.get("DOCKER_HOST") if not override else None
        if not host:
            self._env.update({"DOCKER_CONTEXT": override} if override else {})
            host = self._probe(
                "docker_context_unavailable",
                "context",
                "inspect",
                "--format",
                "{{.Endpoints.docker.Host}}",
            )
            self._env.pop("DOCKER_CONTEXT", None)
        try:
            target = urlsplit(host)
        except ValueError:
            raise EndpointError(
                "docker_endpoint_unsupported",
                "Roplu requires a local Docker Unix socket",
            ) from None
        if (
            target.scheme != "unix"
            or target.netloc
            or target.query
            or target.fragment
            or not target.path.startswith("/")
        ):
            raise EndpointError(
                "docker_endpoint_unsupported",
                "Roplu requires a local Docker Unix socket",
            )
        try:
            is_socket = Path(target.path).is_socket()
        except OSError:
            is_socket = False
        if not is_socket:
            raise EndpointError(
                "docker_socket_unavailable", "Roplu requires a local Docker Unix socket"
            )
        self._cli.extend(["--host", host])
        self.daemon_id = self._daemon_identity()

    def _daemon_identity(self) -> str:
        identity = self._probe(
            "docker_engine_unavailable", "info", "--format", "{{.ID}}"
        )
        if not identity or any(c.isspace() for c in identity):
            raise PreflightError(
                "docker_engine_identity_unverified", "no Docker daemon identity"
            )
        return identity

    def _probe(self, code: str, *args: str) -> str:
        """Attach a safe stage identifier while retaining failure categories."""
        try:
            return self.command(*args)
        except TimeoutError:
            raise PreflightTimeout(
                code, "Docker observation exceeded time limit"
            ) from None
        except (OSError, RuntimeError, UnicodeError):
            raise PreflightError(code, "Docker observation unavailable") from None

    def _release(self) -> str:
        """Return the release that the pinned engine reports now."""
        raw = self._probe(
            "docker_engine_unavailable",
            "info",
            "--format",
            "[{{json .ID}},{{json .ServerVersion}}]",
        )
        try:
            fields = json.loads(raw)
        except (ValueError, RecursionError):
            fields = None
        if (
            not isinstance(fields, list)
            or len(fields) != 2
            or not all(isinstance(value, str) and value for value in fields)
        ):
            raise PreflightError(
                "docker_engine_identity_unverified", "incomplete Docker observation"
            )
        if fields[0] != self.daemon_id:
            raise PreflightError(
                "docker_engine_changed", "Docker daemon identity changed"
            )
        return fields[1]

    def verify_supported(self) -> None:
        """Recheck the identity and refuse a release that can misreport a crash."""
        affected = _misreports_crash(self._release())
        if affected is None:
            raise PreflightError(
                "docker_engine_version_unverified",
                "Docker Engine reports a release that Roplu does not recognize",
            )
        if affected:
            raise PreflightError(
                "docker_engine_version_unsupported",
                "Docker Engine 24.0.0 to 24.0.2 can report a crashed test as passed; "
                "use 24.0.3 or later",
            )

    def verify(self) -> None:
        if self._daemon_identity() != self.daemon_id:
            raise PreflightError(
                "docker_engine_changed", "Docker daemon identity changed"
            )

    def command(
        self,
        *args: str,
        payload: bytes | None = None,
        timeout: int = 10,
        attach: bool = False,
    ) -> str:
        """Request only fixed, small projections. Attached test output is discarded."""
        output = self.output(*args, payload=payload, timeout=timeout, attach=attach)
        return output.decode("utf-8").strip()

    def output(
        self,
        *args: str,
        payload: bytes | None = None,
        timeout: int = 10,
        attach: bool = False,
    ) -> bytes:
        """Return a small answer exactly as the CLI printed it."""
        try:
            result = subprocess.run(
                [*self._cli, *args],
                env=self._env,
                timeout=timeout,
                input=payload,
                stdin=subprocess.DEVNULL if payload is None else None,
                stdout=subprocess.DEVNULL if attach else subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError("Docker operation exceeded time limit") from None
        except OSError:
            raise RuntimeError("Docker CLI unavailable") from None
        if attach:
            # A test failure can also yield a nonzero CLI status. Always inspect.
            return b""
        if result.returncode or len(result.stdout) > 65536:
            raise RuntimeError(
                f"Docker {args[0]} failed or returned excessive metadata"
            )
        return result.stdout
