"""Status contract with a real database and synthetic execution evidence."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu import __version__
from roplu.execution import attempts
from roplu.workers import registry
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database, utcnow
from roplu.api.views import overview


class OverviewTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name).resolve())
        self.limits = Config(self.db.home).limits()

    def reserve(self) -> str:
        registry.register(self.db, "node", "worker", "slot")
        return attempts.reserve(
            self.db, "task", "slot", "a" * 40, IMAGE, self.limits, "daemon"
        )

    def test_empty_snapshot(self) -> None:
        with patch.object(self.db, "read", wraps=self.db.read) as read:
            result = overview(self.db)
            read.assert_called_once_with()
        self.assertEqual(result["schema"], "roplu.v1")
        self.assertEqual(result["version"], __version__)
        self.assertEqual(
            result["backend"],
            {"name": "docker", "image": IMAGE, "profile": "node-test"},
        )
        self.assertIs(result["drain"], False)
        self.assertEqual(result["attempts"], [])
        self.assertEqual(result["capacity"]["total"], 0)
        self.assertNotIn(str(self.db.home), json.dumps(result))

    def test_worker_freshness_is_derived_and_global_drain_is_separate(self) -> None:
        for worker in ("fresh", "missing", "stale"):
            registry.register(self.db, "node", worker, worker)
        registry.drain(self.db, "fresh", True)
        with self.db.write() as conn:
            conn.execute("UPDATE workers SET heartbeat_at = NULL WHERE id='missing'")
            conn.execute(
                "UPDATE workers SET heartbeat_at = '2000-01-01T00:00:00Z' WHERE id='stale'"
            )
        result = overview(self.db, ttl_s=60)
        self.assertIs(result["drain"], False)
        self.assertEqual(result["ttl_s"], 60)
        self.assertEqual(
            [w["effective_health"] for w in result["workers"]],
            ["OK", "UNKNOWN", "STALE"],
        )
        with self.db.write() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) FROM workers WHERE health='OK'"
                ).fetchone()[0],
                3,
            )
            conn.execute("INSERT INTO settings VALUES ('drain', '1')")
        self.assertIs(overview(self.db)["drain"], True)

    def test_free_slots_are_distinct_from_eligible_slots(self) -> None:
        from roplu.workers import planning

        for worker in ("up", "down", "drained"):
            registry.register(self.db, "node", worker, worker)
        registry.drain(self.db, "drained", True)
        registry.heartbeat(self.db, "down", "UNKNOWN")
        report = overview(self.db)
        self.assertEqual(report["capacity"]["free"], 3)
        self.assertEqual(report["counts"]["eligible"], 1)
        self.assertEqual(
            report["counts"]["eligible"], planning.advice(self.db)["eligible"]
        )
        with self.db.write() as conn:
            conn.execute("INSERT INTO settings VALUES ('drain', '1')")
        self.assertEqual(overview(self.db)["counts"]["eligible"], 0)
        with self.db.write() as conn:
            conn.execute("UPDATE settings SET value='invalid' WHERE key='drain'")
        with self.assertRaisesRegex(ValueError, "invalid global drain"):
            self.reserve()
        with self.assertRaisesRegex(ValueError, "invalid global drain"):
            overview(self.db)

    def test_hold_retains_capacity_until_verified_release(self) -> None:
        key = self.reserve()
        self.assertEqual(overview(self.db)["capacity"]["leased"], 1)
        identity = {"attempt_id": key, "daemon_id": "daemon", "container_id": "b" * 64}
        attempts.starting(self.db, key)
        attempts.bind(self.db, key, identity["container_id"])
        attempts.running(self.db, key)
        attempts.stage(
            self.db, key, identity | {"exit_code": 0, "outcome": "SUCCEEDED"}, b"result"
        )
        attempts.hold(self.db, key, "cleanup pending")
        held = overview(self.db)
        self.assertEqual(
            held["capacity"], {"total": 1, "free": 0, "leased": 0, "held": 1}
        )
        self.assertEqual(
            held["workers"][0]["active_memory_mb"], self.limits["memory_mb"]
        )
        self.assertEqual(held["workers"][0]["active_cpus"], self.limits["cpus"])
        self.assertEqual(
            held["attempts"], [attempts.fetch(self.db, key) | {"worker_id": "worker"}]
        )
        attempts.release(self.db, key, identity | {"absent": True})
        released = overview(self.db)
        self.assertEqual(
            released["capacity"], {"total": 1, "free": 1, "leased": 0, "held": 0}
        )
        self.assertEqual(released["workers"][0]["active_memory_mb"], 0)
        self.assertEqual(released["workers"][0]["active_cpus"], 0)
        self.assertEqual(
            released["attempts"],
            [attempts.fetch(self.db, key) | {"worker_id": "worker"}],
        )

    def test_history_limit_preserves_old_active_attempt(self) -> None:
        key = self.reserve()
        attempts.hold(self.db, key, "pending")
        stamp = utcnow()
        with self.db.write() as conn:
            conn.executemany(
                """INSERT INTO attempts(id, task_id, resource_id, phase, created_at,
                   updated_at, input_revision, image, limits, daemon_id)
                   VALUES (?, 'job', 'slot', 'RELEASED', ?, ?, ?, ?, ?, 'daemon')""",
                [
                    (str(i), stamp, stamp, "a" * 40, IMAGE, json.dumps(self.limits))
                    for i in range(102)
                ],
            )
        result = overview(self.db)
        self.assertEqual(result["counts"]["attempts"], 103)
        self.assertEqual(result["counts"]["active"], 1)
        self.assertEqual(
            [a["id"] for a in result["attempts"]],
            [str(i) for i in range(101, 1, -1)] + [key],
        )
