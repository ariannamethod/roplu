"""Exercise the packaged HTTP API on an ephemeral loopback port."""

import json
import unittest
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from fake_engine import FakeEngine
from roplu import __version__
from roplu.evidence import artifacts, records
from roplu.api import metrics, views
from roplu.execution import runner
from roplu.state.config import Config
from roplu.state.db import Database
from roplu.workers.registry import register
from roplu.api.server import make_server
from roplu.execution.workload import demo, revision


class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = Config(Path(folder.name).resolve() / "state")
        self.db = Database(self.cfg.home)
        register(self.db, "node", "worker", "slot")
        server = make_server(self.db, port=0, ttl_s=45)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        self.port = server.server_port
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)

    def request(
        self,
        path: str,
        status: int = 200,
        *,
        method: str = "GET",
        mime: str = "application/json",
    ) -> bytes:
        connection = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request(method, path)
            with connection.getresponse() as response:
                self.assertEqual(response.status, status, path)
                self.assertEqual(response.headers.get_content_type(), mime, path)
                body = response.read()
                self.assertNotIn(str(self.cfg.home).encode(), body)
                if status >= 400:
                    self.assertIsInstance(json.loads(body)["error"], str)
                return body
        finally:
            connection.close()

    def submit(self) -> str:
        return runner.submit(self.db, FakeEngine(), self.cfg, "task", "slot", demo())[
            "id"
        ]

    def test_status_health_and_metrics(self) -> None:
        self.assertEqual(
            json.loads(self.request("/healthz")),
            {"status": "ok", "version": __version__},
        )
        self.submit()
        actual = json.loads(self.request("/api/v1/status"))
        expected = views.overview(self.db, ttl_s=45)
        self.assertTrue(actual.pop("generated_at"))
        expected.pop("generated_at")
        self.assertEqual(actual, expected)
        self.assertEqual(
            self.request("/metrics", mime="text/plain").decode(),
            metrics.render(self.db, 45),
        )

    def test_record_and_exact_artifact_bytes(self) -> None:
        key = self.submit()
        record = json.loads(self.request(f"/api/v1/attempts/{key}"))
        self.assertEqual(record, records.attempt_record(self.db, key))
        self.assertTrue(records.verify_record(record))
        body = self.request(f"/api/v1/artifacts/{key}", mime="application/octet-stream")
        self.assertEqual(body, artifacts.read_bytes(self.db, key))
        self.assertEqual(revision(body), record["artifact"]["digest"])
        self.assertEqual(len(body), record["artifact"]["size"])

    def test_events_are_exclusive_and_ordered(self) -> None:
        self.submit()
        events = metrics.events(self.db)
        self.assertGreater(len(events), 1)
        for cursor, page in (
            (0, events),
            (events[0]["seq"], events[1:]),
            (events[-1]["seq"], []),
        ):
            actual = json.loads(self.request(f"/api/v1/events?after={cursor}"))
            self.assertEqual(actual, {"events": page})
        self.request("/api/v1/events?after=-1", 400)

    def test_missing_attempt_and_artifact(self) -> None:
        for collection in ("attempts", "artifacts"):
            self.request(f"/api/v1/{collection}/{'0' * 32}", 404)

    def test_corrupt_artifact_is_withheld(self) -> None:
        key = self.submit()
        with self.db.write() as conn:
            conn.execute(
                "UPDATE artifacts SET body=? WHERE attempt_id=?", (b"changed", key)
            )
        self.request(f"/api/v1/artifacts/{key}", 409)
        record = json.loads(self.request(f"/api/v1/attempts/{key}"))
        self.assertFalse(record["artifact"]["verified"])

    def test_no_state_changes(self) -> None:
        key = self.submit()
        before = records.attempt_record(self.db, key)
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            self.request(f"/api/v1/attempts/{key}", 405, method=method)
        self.assertEqual(records.attempt_record(self.db, key), before)

    def test_served_contract(self) -> None:
        spec = json.loads(self.request("/openapi.json"))
        self.assertEqual(spec["info"]["version"], __version__)
        self.assertEqual(
            set(spec["paths"]),
            {
                "/api/v1/status",
                "/api/v1/events",
                "/api/v1/attempts/{id}",
                "/api/v1/artifacts/{id}",
                "/healthz",
                "/metrics",
                "/openapi.json",
            },
        )
        for route in spec["paths"].values():
            self.assertEqual(set(route), {"get"})
            self.assertIn("200", route["get"]["responses"])
