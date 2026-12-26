"""Exercise admission using an isolated SQLite database and synthetic workers."""

import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.registry import drain, heartbeat, register
from roplu.execution.reservations import reserve


class AdmissionTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name).resolve() / "state")
        register(self.db, "node", "worker", "slot")
        self.limits = Config(self.db.home, cpus=1.25).limits()

    def admit(self, *, ttl_s: int = 120) -> str:
        return reserve(
            self.db,
            "task",
            "slot",
            "sha256:" + "a" * 64,
            IMAGE,
            self.limits,
            "daemon",
            ttl_s=ttl_s,
        )

    def test_limit_validation(self) -> None:
        valid = self.limits.copy()
        for limits in (
            {},
            dict(valid, extra=1),
            dict(valid, cpus=float("nan")),
            dict(valid, cpus=1),
            dict(valid, timeout_s=True),
            dict(valid, memory_mb=15),
            dict(valid, pids=1025),
            dict(valid, pids=19),
            dict(valid, timeout_s=0.1),
        ):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                self.limits = limits
                self.admit()
        self.limits = valid
        for ttl in (0, True, 86401):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                self.admit(ttl_s=ttl)

    def test_identity_and_profile(self) -> None:
        revision = "a" * 40
        for task, slot, rev, image, daemon in (
            ("../task", "slot", revision, IMAGE, "daemon"),
            ("task", "/slot", revision, IMAGE, "daemon"),
            ("task", "slot", "sha256:bad", IMAGE, "daemon"),
            ("task", "slot", revision, "node:latest", "daemon"),
            ("task", "slot", revision, IMAGE, " "),
        ):
            with (
                self.subTest(task=task, slot=slot, rev=rev, image=image, daemon=daemon),
                self.assertRaises(ValueError),
            ):
                reserve(self.db, task, slot, rev, image, self.limits, daemon)
        with self.assertRaises(KeyError):
            reserve(self.db, "task", "missing", revision, IMAGE, self.limits, "daemon")
        for backend, capabilities in (("other", '["node-test"]'), ("docker", "[]")):
            with self.db.write() as conn:
                conn.execute(
                    "UPDATE workers SET backend=?, capabilities=?",
                    (backend, capabilities),
                )
            with self.assertRaises(ValueError):
                self.admit()

    def test_drain_and_health(self) -> None:
        drain(self.db, "worker", True)
        with self.assertRaises(ValueError):
            self.admit()
        drain(self.db, "worker", False)
        for health in ("UNKNOWN", "UNHEALTHY"):
            heartbeat(self.db, "worker", health)
            with self.assertRaises(ValueError):
                self.admit()
        heartbeat(self.db, "worker")
        with self.db.write() as conn:
            conn.execute("INSERT INTO settings VALUES ('drain', '1')")
        with self.assertRaises(ValueError):
            self.admit()
        with self.db.write() as conn:
            conn.execute("UPDATE settings SET value='0' WHERE key='drain'")
        self.admit()

    def test_heartbeat_window(self) -> None:
        with patch(
            "roplu.execution.reservations.utcnow", return_value="2026-01-01T00:01:00Z"
        ):
            for stamp in (
                None,
                "invalid",
                "2026-01-01T00:01:00",
                "2026-01-01T00:01:00.000001Z",
                "2025-12-31T23:59:59.999999Z",
            ):
                with self.db.write() as conn:
                    conn.execute("UPDATE workers SET heartbeat_at=?", (stamp,))
                with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                    self.admit(ttl_s=60)
            with self.db.write() as conn:
                conn.execute("UPDATE workers SET heartbeat_at='2026-01-01T00:00:00Z'")
            self.admit(ttl_s=60)

    def test_duplicate_preserves_reservation_and_event(self) -> None:
        attempt = self.admit()
        with self.assertRaises(ValueError):
            self.admit()
        with self.db.read() as conn:
            (row,) = conn.execute("SELECT * FROM attempts")
            (event,) = conn.execute("SELECT * FROM events")
        self.assertEqual((row["id"], row["phase"]), (attempt, "RESERVED"))
        self.assertEqual(json.loads(row["limits"]), self.limits)
        self.assertEqual(
            (event["attempt_id"], event["kind"], event["at"]),
            (attempt, "RESERVED", row["created_at"]),
        )

    def test_digest_spelling_cannot_create_a_second_reservation(self) -> None:
        for index, prefix in enumerate(("", "sha256:")):
            with self.subTest(prefix=prefix):
                a, b = f"a-{index}", f"b-{index}"
                register(self.db, "node", "worker", a)
                register(self.db, "node", "worker", b)
                task = f"task-{index}"
                digest = "a" * 64
                reserve(self.db, task, a, prefix + digest, IMAGE, self.limits, "daemon")
                other = digest if prefix else "sha256:" + digest
                with self.assertRaisesRegex(ValueError, "already active"):
                    reserve(self.db, task, b, other, IMAGE, self.limits, "daemon")

    def test_event_failure_rolls_back_reservation(self) -> None:
        with self.db.write() as conn:
            conn.execute("""CREATE TRIGGER fail_event BEFORE INSERT ON events
                            BEGIN SELECT RAISE(ABORT, 'event failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.admit()
        with self.db.read() as conn:
            self.assertIsNone(conn.execute("SELECT * FROM attempts").fetchone())
