"""Synthetic snapshots for the observation-only planner."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu import cli
from roplu.execution import attempts, restart
from roplu.state import maintenance
from roplu.workers import registry
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.planning import advice, capacity_summary


class PlanningTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = self.enterContext(TemporaryDirectory())
        self.db = Database(Path(folder).resolve() / "state")

    def test_summary_is_counts_only_on_a_mixed_fleet(self) -> None:
        for worker, resource in [
            ("ready", "slot-alpha"),
            ("quiet", "slot-beta"),
            ("quiet", "slot-gamma"),
            ("private-worker", "slot-delta"),
        ]:
            registry.register(self.db, "private-node", worker, resource)
        registry.drain(self.db, "quiet", True)
        key = attempts.reserve(
            self.db,
            "private-task",
            "slot-delta",
            "a" * 64,
            IMAGE,
            Config(self.db.home).limits(),
            "daemon",
        )
        attempts.hold(self.db, key, "private evidence")
        before = self.db.path.read_bytes()
        with (
            patch.object(self.db, "write", side_effect=AssertionError),
            patch.object(self.db, "read", wraps=self.db.read) as reader,
        ):
            report = capacity_summary(self.db)
        reader.assert_called_once_with()
        self.assertEqual(before, self.db.path.read_bytes())
        self.assertEqual(report["schema"], "roplu.capacity-summary.v1")
        self.assertTrue(report["observation_only"])
        self.assertEqual(report["eligible"], 1)
        self.assertEqual(report["total"], 4)
        self.assertEqual(report["blocked_by"], {"hold": 1, "worker_drain": 2})
        self.assertEqual(report["pending_count"], 1)
        self.assertEqual(report["health_counts"]["OK"], 3)
        self.assertFalse(report["drain"])
        self.assertEqual(
            report["total"], report["eligible"] + sum(report["blocked_by"].values())
        )
        for token in ("private", key, "slot-", "quiet", "ready"):
            self.assertNotIn(token, json.dumps(report))
        self.assertNotIn("blocked_by", advice(self.db))

    def test_summary_command_leaves_missing_home_missing(self) -> None:
        home = self.db.home.parent / "unused"
        err = io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--home", str(home), "--json", "advice", "--summary"])
        self.assertNotEqual(code, 0)
        self.assertIn("error", json.loads(err.getvalue()))
        self.assertFalse(home.exists())

    def test_summary_cli_counts_slots_once_under_drain(self) -> None:
        registry.register(self.db, "node", "drained-worker", "example-slot")
        registry.drain(self.db, "drained-worker", True)
        maintenance.set_drain(self.db, True)
        raw = io.StringIO()
        with (
            redirect_stdout(raw),
            patch.object(cli, "_docker", side_effect=AssertionError),
        ):
            code = cli.main(
                ["--home", str(self.db.home), "--json", "advice", "--summary"]
            )
        self.assertEqual(code, 0)
        data = json.loads(raw.getvalue())
        self.assertEqual(data["blocked_by"], {"global_drain": 1})
        self.assertTrue(data["drain"])
        self.assertEqual(data["eligible"], 0)
        self.assertNotIn("example-slot", raw.getvalue())

    def test_summary_distinguishes_empty_inventory_from_stale_heartbeats(self) -> None:
        empty = capacity_summary(self.db)
        self.assertEqual(empty["total"], 0)
        self.assertEqual(empty["warnings"], ["incomplete_inventory"])
        self.assertEqual(empty["blocked_by"], {})
        registry.register(self.db, "node", "worker", "slot")
        with self.db.write() as conn:
            conn.execute("UPDATE workers SET heartbeat_at='2026-01-01T00:00:00Z'")
        with patch(
            "roplu.workers.planning.utcnow", return_value="2026-01-01T00:00:15Z"
        ):
            self.assertEqual(capacity_summary(self.db, 15)["eligible"], 1)
            stale = capacity_summary(self.db, 14)
            self.assertEqual(stale["ttl_s"], 14)
            self.assertEqual(stale["blocked_by"], {"stale": 1})
            self.assertEqual(stale["health_counts"]["STALE"], 1)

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
