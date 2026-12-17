"""Read-only HTTP interface for one trusted machine. Loopback is not authentication."""

import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from roplu import __version__
from roplu.evidence import artifacts, records
from roplu.api import gates
from roplu.api import metrics, views
from roplu.state.db import Database

_ROOT = Path(__file__).parents[1]
_JSON = "application/json; charset=utf-8"
_ASSETS = {
    "/": ("static/index.html", "text/html; charset=utf-8"),
    "/favicon.svg": ("static/favicon.svg", "image/svg+xml; charset=utf-8"),
    "/appearance.js": ("static/appearance.js", "text/javascript; charset=utf-8"),
    "/app.js": ("static/app.js", "text/javascript; charset=utf-8"),
    "/odd.js": ("static/odd.js", "text/javascript; charset=utf-8"),
    "/odd.css": ("static/odd.css", "text/css; charset=utf-8"),
    "/style.css": ("static/style.css", "text/css; charset=utf-8"),
    "/openapi.json": ("openapi.json", _JSON),
}
_Response = tuple[int, str, bytes]


def _json(data: dict, status: int = 200) -> _Response:
    return status, _JSON, records.canonical(data)


def _read(db: Database, target: str, ttl_s: int) -> _Response:
    if target in _ASSETS:
        name, mime = _ASSETS[target]
        return 200, mime, (_ROOT / name).read_bytes()
    if target == "/healthz":
        with db.read() as conn:
            conn.execute("SELECT 1 FROM attempts LIMIT 1").fetchone()
        return _json({"status": "ok", "version": __version__})
    if target == "/metrics":
        return (
            200,
            "text/plain; version=0.0.4; charset=utf-8",
            metrics.render(db, ttl_s).encode(),
        )
    if target == "/api/v1/status":
        return _json(views.overview(db, ttl_s))
    path, separator, query = target.partition("?")
    if path == "/api/v1/events":
        after = 0
        if separator:
            cursor = re.fullmatch(r"after=([0-9]{1,19})", query)
            if not cursor or int(cursor[1]) >= 2**63:
                return _json({"error": "Invalid event cursor"}, 400)
            after = int(cursor[1])
        return _json({"events": metrics.events(db, after)})
    match = re.fullmatch(r"/api/v1/(attempts|artifacts)/([0-9a-f]{32})", target)
    if match:
        kind, key = match.groups()
        try:
            if kind == "attempts":
                return _json(records.attempt_record(db, key))
            try:
                return 200, "application/octet-stream", artifacts.read_bytes(db, key)
            except ValueError:
                return _json({"error": "Artifact verification failed"}, 409)
        except KeyError:
            return _json({"error": "Not found"}, 404)
    return _json({"error": "Not found"}, 404)


def make_server(
    db: Database, port: int = 0, *, ttl_s: int = 120
) -> ThreadingHTTPServer:
    """Bind IPv4 loopback only. The caller owns serving and closing the socket."""
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("invalid port")
    if type(ttl_s) is not int or not 1 <= ttl_s <= 86400:
        raise ValueError("invalid heartbeat TTL")

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, format: str, *args: object) -> None:
            pass

        def _send(self, status: int, mime: str, body: bytes) -> None:
            self.close_connection = True
            self.send_response_only(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            if status == 405:
                self.send_header("Allow", "GET")
            for name, value in gates.headers().items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def send_error(
            self, code: int, message: str | None = None, explain: str | None = None
        ) -> None:
            # The standard handler reflects request text into HTML error pages.
            if code == 501:
                self._send(*_json({"error": "Only GET is supported"}, 405))
            else:
                self._send(*_json({"error": "Invalid request"}, code))

        def do_GET(self) -> None:
            hosts = self.headers.get_all("Host", [])
            origins = self.headers.get_all("Origin", [])
            origin = origins[0] if origins else None
            if (
                len(hosts) != 1
                or len(origins) > 1
                or not gates.allowed_host(hosts[0], bound_port)
                or not gates.allowed_origin(origin, bound_port)
                or (
                    origin is not None
                    and origin.lower() != f"http://{hosts[0].lower()}"
                )
                or self.headers.get("Sec-Fetch-Site", "none")
                not in ("same-origin", "none")
            ):
                self._send(*_json({"error": "Forbidden"}, 403))
                return
            # BaseHTTPRequestHandler normalizes leading double slashes.
            if self.requestline.split()[1] != self.path:
                self._send(*_json({"error": "Invalid request target"}, 400))
                return
            try:
                response = _read(db, self.path, ttl_s)
            except Exception:
                # Database and filesystem exceptions can contain local paths.
                response = _json({"error": "Service unavailable"}, 503)
            self._send(*response)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    bound_port = server.server_port
    return server
