"""Synthetic snapshots for the observation-only planner."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu.execution import attempts, restart
from roplu.state import maintenance
from roplu.workers import registry
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.planning import advice


class PlanningTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = self.enterContext(TemporaryDirectory())
        self.db = Database(Path(folder).resolve() / "state")

    def test_empty_and_missing_state(self) -> None:
        report = advice(self.db)
        self.assertEqual(report["eligible"], 0)
        self.assertIn("incomplete_inventory", report["warnings"])
        with self.assertRaises(ValueError):
            advice(self.db, True)
        self.db.path.unlink()
        with self.assertRaises(FileNotFoundError):
            advice(self.db)
        self.assertFalse(self.db.path.exists())

    def test_health_is_per_worker_and_freshness_inclusive(self) -> None:
        with patch(
            "roplu.workers.registry.utcnow", return_value="2026-01-01T00:00:00Z"
        ):
            for key in ("ok", "old", "missing", "bad"):
                registry.register(self.db, "node", key, key)
            registry.register(self.db, "node", "ok", "other")
            registry.heartbeat(self.db, "bad", "UNHEALTHY")
        with self.db.write() as conn:
            conn.execute("UPDATE workers SET heartbeat_at=NULL WHERE id='missing'")
            conn.execute(
                "UPDATE workers SET heartbeat_at='2025-12-31T23:59:59Z' WHERE id='old'"
            )
        with patch(
            "roplu.workers.planning.utcnow", return_value="2026-01-01T00:02:00Z"
        ):
            report = advice(self.db)
        self.assertEqual(
            report["health_counts"], dict(OK=1, UNKNOWN=1, UNHEALTHY=1, STALE=1)
        )
        self.assertEqual(report["total"], 5)
        self.assertEqual(report["eligible"], 2)
        self.assertEqual(report["warnings"], ["incomplete_health", "widespread_outage"])
        self.assertEqual(
            report["blocked"],
            [
                {"resource_id": "bad", "reason": "unhealthy"},
                {"resource_id": "missing", "reason": "unknown"},
                {"resource_id": "old", "reason": "stale"},
            ],
        )

    def test_profile_outage_marker_and_drain(self) -> None:
        for key in ("unsupported", "draining", "marked", "future"):
            registry.register(self.db, "node", key, key)
        registry.drain(self.db, "draining", True)
        with self.db.write() as conn:
            conn.execute("UPDATE workers SET capabilities='[]' WHERE id='unsupported'")
            conn.execute(
                "UPDATE workers SET unhealthy_since=heartbeat_at WHERE id='marked'"
            )
            conn.execute(
                "UPDATE workers SET heartbeat_at='9999-01-01T00:00:00Z' WHERE id='future'"
            )
        report = advice(self.db)
        self.assertEqual(report["eligible"], 0)
        self.assertEqual(
            [r["reason"] for r in report["blocked"]],
            ["worker_drain", "unknown", "unhealthy", "unsupported_profile"],
        )
        registry.register(self.db, "node", "healthy", "healthy")
        maintenance.set_drain(self.db, True)
        report = advice(self.db)
        self.assertTrue(report["drain"])
        self.assertEqual(report["eligible"], 0)
        self.assertEqual({r["reason"] for r in report["blocked"]}, {"global_drain"})

    def test_pending_and_inventory_share_one_read_only_transaction(self) -> None:
        for slot in ("a", "b"):
            registry.register(self.db, "node", "worker", slot)
            key = attempts.reserve(
                self.db,
                f"task-{slot}",
                slot,
                "a" * 64,
                IMAGE,
                Config(self.db.home).limits(),
                "daemon",
            )
        attempts.hold(self.db, key, "private evidence")
        expected = restart.plan(self.db)
        before = self.db.path.read_bytes()
        with (
            patch.object(self.db, "write", side_effect=AssertionError),
            patch.object(self.db, "read", wraps=self.db.read) as reader,
        ):
            report = advice(self.db)
            reader.assert_called_once_with()
        self.assertEqual(self.db.path.read_bytes(), before)
        self.assertEqual(report["schema"], "roplu.advice.v1")
        self.assertIs(report["observation_only"], True)
        self.assertEqual(report["attempts"], expected)
        self.assertNotIn("private evidence", str(report))
        self.assertEqual(report["eligible"], 0)
        self.assertEqual([r["reason"] for r in report["blocked"]], ["leased", "hold"])
        self.assertEqual(
            report["recommendations"],
            ["roplu status", "roplu workers", "roplu resources", "roplu pending"],
        )
