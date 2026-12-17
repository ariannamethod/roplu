"""Read-only client for a trusted Roplu server on IPv4 loopback."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPConnection, HTTPException

from roplu.evidence.records import verify_record

_MAX_BYTES = 16 * 1024 * 1024


class ClientError(RuntimeError):
    """The local server was unavailable or returned unusable data."""


@dataclass(frozen=True, slots=True)
class Client:
    """Read local snapshots. Digests check consistency, not server identity."""

    port: int
    timeout: float = 5.0

    def __post_init__(self) -> None:
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("invalid port")
        if type(self.timeout) not in (int, float) or not 0 < self.timeout <= 86400:
            raise ValueError("timeout must be positive and at most 86400 seconds")

    def _get(self, path: str, mime: str = "application/json") -> bytes:
        # Direct connections neither consult proxy settings nor follow redirects.
        conn = HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            conn.request(
                "GET", "/api/v1/" + path, headers={"Host": f"127.0.0.1:{self.port}"}
            )
            with conn.getresponse() as response:
                if response.status != 200:
                    raise ClientError(f"Roplu returned HTTP {response.status}")
                if response.headers.get_content_type() != mime:
                    raise ClientError("unexpected response type")
                size = response.length
                if size is None or not 0 <= size <= _MAX_BYTES:
                    raise ClientError("missing or excessive response length")
                return response.read()
        except (OSError, HTTPException, ValueError) as exc:
            raise ClientError("local request failed") from exc
        finally:
            conn.close()

    def _json(self, path: str) -> dict[str, object]:
        try:
            data = json.loads(self._get(path).decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise ClientError("invalid JSON response") from exc
        if not isinstance(data, dict):
            raise ClientError("expected a JSON object")
        return data

    def status(self) -> dict[str, object]:
        data = self._json("status")
        if data.get("schema") != "roplu.v1":
            raise ClientError("unexpected status schema")
        return data

    def attempt(self, attempt_id: str) -> dict[str, object]:
        if not isinstance(attempt_id, str) or not re.fullmatch(
            "[0-9a-f]{32}", attempt_id
        ):
            raise ValueError("invalid attempt ID")
        data = self._json(f"attempts/{attempt_id}")
        row = data.get("attempt")
        if (
            not isinstance(row, dict)
            or row.get("id") != attempt_id
            or not verify_record(data)
        ):
            raise ClientError("attempt verification failed")
        return data

    def artifact(self, attempt_id: str) -> bytes:
        metadata = self.attempt(attempt_id)["artifact"]
        if not isinstance(metadata, dict):
            raise ClientError("attempt has no artifact")
        body = self._get(f"artifacts/{attempt_id}", "application/octet-stream")
        if (
            len(body) != metadata["size"]
            or "sha256:" + sha256(body).hexdigest() != metadata["digest"]
        ):
            raise ClientError("artifact verification failed")
        return body

    def events(self, after: int = 0) -> list[dict[str, object]]:
        if type(after) is not int or not 0 <= after < 2**63:
            raise ValueError("invalid event cursor")
        page = self._json(f"events?after={after}").get("events")
        if not isinstance(page, list) or len(page) > 100:
            raise ClientError("invalid event page")
        for event in page:
            seq = event.get("seq") if isinstance(event, dict) else None
            if type(seq) is not int or not after < seq < 2**63:
                raise ClientError("invalid event sequence")
            after = seq
        return page
