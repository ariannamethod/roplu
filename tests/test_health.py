"""Synthetic observations and one-shot worker expiry."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu.execution import attempts
from roplu.workers import health, registry
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database


class ObservationTests(unittest.TestCase):
    def test_freshness_and_offsets(self) -> None:
        for stamp, reported, expected in (
            (None, "OK", "UNKNOWN"),
            ("invalid", "OK", "UNKNOWN"),
            ("2026-01-01T00:00:00", "OK", "UNKNOWN"),
            ("2026-01-01T00:02:01Z", "OK", "UNKNOWN"),
            ("2026-01-01T02:00:00+02:00", "OK", "OK"),
            ("2026-01-01T00:02:00Z", "UNHEALTHY", "UNHEALTHY"),
            ("2026-01-01T00:02:00Z", "other", "UNKNOWN"),
            ("2025-12-31T23:59:59.999999Z", "UNKNOWN", "STALE"),
        ):
            with self.subTest(stamp=stamp, reported=reported):
                self.assertEqual(
                    health.evaluate(
                        stamp, reported, now="2026-01-01T00:02:00Z", ttl_s=120
                    ),
                    expected,
                )

    def test_thresholds(self) -> None:
        self.assertEqual(health.classify(), "UNKNOWN")
        self.assertEqual(
            health.classify(disk_free_pct=10, memory_free_pct=10, latency_ms=1000), "OK"
        )
        for sample in (
            {"disk_free_pct": 9},
            {"memory_free_pct": 0},
            {"latency_ms": 1001},
        ):
            self.assertEqual(health.classify(**sample), "UNHEALTHY")
        for sample in (
            {"disk_free_pct": 101},
            {"memory_free_pct": -1},
            {"latency_ms": float("nan")},
        ):
            self.assertEqual(health.classify(**sample), "UNKNOWN")


class ExpiryTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name).resolve() / "state")
        registry.register(self.db, "node", "worker", "slot")

    def reserve(self, slot: str = "slot") -> str:
        return attempts.reserve(
            self.db,
            f"task-{slot}",
            slot,
            "sha256:" + "a" * 64,
            IMAGE,
            Config(self.db.home).limits(),
            "daemon",
        )

    def age(self) -> None:
        with self.db.write() as conn:
            conn.execute(
                "UPDATE workers SET heartbeat_at='2000-01-01T00:00:00Z' WHERE id='worker'"
            )

    def test_only_stale_workers_and_new_holds(self) -> None:
        registry.register(self.db, "node", "other", "fresh")
        registry.register(self.db, "node", "worker", "extra")
        key, fresh, extra = self.reserve(), self.reserve("fresh"), self.reserve("extra")
        attempts.hold(self.db, extra, "prior")
        self.age()
        self.assertEqual(health.expire(self.db), [key])
        self.assertEqual(health.expire(self.db), [])
        self.assertEqual(attempts.fetch(self.db, fresh)["phase"], "RESERVED")
        self.assertEqual(attempts.fetch(self.db, extra)["reason"], "prior")
        self.assertEqual(attempts.fetch(self.db, key)["reason"], "heartbeat expired")
        with self.db.read() as conn:
            worker = conn.execute("SELECT * FROM workers WHERE id='worker'").fetchone()
            self.assertEqual(worker["health"], "UNKNOWN")
            self.assertIsNotNone(worker["unhealthy_since"])

    def test_staged_evidence_survives_expiry(self) -> None:
        key = self.reserve()
        attempts.starting(self.db, key)
        attempts.bind(self.db, key, "b" * 64)
        attempts.running(self.db, key)
        identity = {"attempt_id": key, "daemon_id": "daemon", "container_id": "b" * 64}
        terminal = dict(identity, exit_code=0, outcome="SUCCEEDED")
        attempts.stage(self.db, key, terminal, b"result")
        self.age()
        self.assertEqual(health.expire(self.db), [key])
        row = attempts.fetch(self.db, key)
        self.assertEqual(row["phase"], "HOLD")
        self.assertEqual(row["terminal"], terminal)
        attempts.release(self.db, key, dict(identity, absent=True))
        self.assertEqual(health.expire(self.db), [])

    def test_refresh_before_writer_lock_wins(self) -> None:
        key = self.reserve()
        self.age()
        peer = Database(self.db.home)
        write = self.db.write

        def refresh_first():
            registry.heartbeat(peer, "worker")
            return write()

        with patch.object(self.db, "write", side_effect=refresh_first):
            self.assertEqual(health.expire(self.db), [])
        self.assertEqual(attempts.fetch(self.db, key)["phase"], "RESERVED")

    def test_event_failure_rolls_back_worker_change(self) -> None:
        key = self.reserve()
        self.age()
        with (
            patch.object(attempts, "_change", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            health.expire(self.db)
        with self.db.read() as conn:
            self.assertEqual(
                conn.execute("SELECT health FROM workers").fetchone()[0], "OK"
            )
        self.assertEqual(attempts.fetch(self.db, key)["phase"], "RESERVED")
