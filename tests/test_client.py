"""Exercise the client using synthetic responses and an in-memory engine."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from fake_engine import FakeEngine
from roplu.evidence import artifacts, records
from roplu.execution import runner, workload
from roplu.api.client import Client, ClientError
from roplu.state.config import Config
from roplu.state.db import Database
from roplu.workers.registry import register


def response(
    body: bytes, mime: str = "application/json", status: int = 200
) -> MagicMock:
    reply = MagicMock(status=status, length=len(body))
    reply.__enter__.return_value = reply
    reply.headers.get_content_type.return_value = mime
    reply.read.return_value = body
    return reply


class ClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = Client(8765)
        transport = patch("roplu.api.client.HTTPConnection")
        self.addCleanup(transport.stop)
        self.transport = transport.start()
        self.conn = self.transport.return_value

    def test_invalid_arguments(self) -> None:
        for port in (0, 65536, True):
            with self.assertRaises(ValueError):
                Client(port)
        for timeout in (False, -1, 0, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Client(1234, timeout)
        for cursor in (-1, 2**63, True):
            with self.assertRaises(ValueError):
                self.client.events(cursor)
        for key in (
            "",
            "A" * 32,
            "../status",
            "http://example.invalid",
            "a" * 32 + "?",
        ):
            with self.assertRaises(ValueError):
                self.client.artifact(key)
        self.transport.assert_not_called()

    def test_local_origin(self) -> None:
        self.conn.getresponse.return_value = response(b'{"schema":"roplu.v1"}')
        self.assertEqual(self.client.status()["schema"], "roplu.v1")
        self.transport.assert_called_once_with("127.0.0.1", 8765, timeout=5.0)
        self.conn.request.assert_called_once_with(
            "GET", "/api/v1/status", headers={"Host": "127.0.0.1:8765"}
        )
        self.conn.close.assert_called_once()

    def test_http_errors_and_redirects(self) -> None:
        for code in (302, 404, 503):
            reply = response(b"private", status=code)
            self.conn.getresponse.return_value = reply
            with self.assertRaisesRegex(ClientError, str(code)):
                self.client.status()
            reply.read.assert_not_called()
        self.assertEqual(self.conn.request.call_count, 3)

    def test_transport_failure(self) -> None:
        self.conn.request.side_effect = TimeoutError
        with self.assertRaises(ClientError):
            self.client.status()
        self.conn.close.assert_called_once()

    def test_malformed_response(self) -> None:
        large = response(b"")
        large.length = 2**32
        for reply in (
            large,
            response(b"{}", "text/html"),
            response(b"[]"),
            response(b"{"),
            response(b"{}"),
        ):
            self.conn.getresponse.return_value = reply
            with self.assertRaises(ClientError):
                self.client.status()
        large.read.assert_not_called()

    def test_events(self) -> None:
        self.conn.getresponse.return_value = response(b'{"events":[{"seq":5}]}')
        self.assertEqual(self.client.events(4), [{"seq": 5}])
        self.conn.request.assert_called_once_with(
            "GET", "/api/v1/events?after=4", headers={"Host": "127.0.0.1:8765"}
        )
        with self.assertRaises(ClientError):
            self.client.events(5)

    def test_verified_artifact(self) -> None:
        with TemporaryDirectory() as folder:
            cfg = Config(Path(folder).resolve() / "state")
            db = Database(cfg.home)
            register(db, "node", "worker", "slot")
            key = runner.submit(db, FakeEngine(), cfg, "task", "slot", workload.demo())[
                "id"
            ]
            record = records.attempt_record(db, key)
            body = artifacts.read_bytes(db, key)
        valid = records.canonical(record)
        record["record_digest"] = ""
        mime = "application/octet-stream"
        self.conn.getresponse.side_effect = [
            response(valid),
            response(body, mime),
            response(valid),
            response(bytes(len(body)), mime),
            response(records.canonical(record)),
        ]
        self.assertEqual(self.client.artifact(key), body)
        with self.assertRaisesRegex(ClientError, "artifact verification"):
            self.client.artifact(key)
        with self.assertRaisesRegex(ClientError, "attempt verification"):
            self.client.attempt(key)
