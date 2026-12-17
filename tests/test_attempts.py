"""Attempt lifecycle tests with synthetic Docker observations and real SQLite."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from roplu.execution import attempts
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.inventory import snapshot
from roplu.workers.registry import drain, heartbeat, register

REVISION = "sha256:" + "a" * 64
CONTAINER = "b" * 64
DAEMON = "local-daemon"


def identity(attempt_id: str) -> dict:
    return {"attempt_id": attempt_id, "daemon_id": DAEMON, "container_id": CONTAINER}


def body(terminal: dict) -> bytes:
    return json.dumps(
        {"input_revision": REVISION, "terminal": terminal},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


class AttemptTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name).resolve() / "state")
        register(self.db, "node", "worker", "slot")
        self.limits = Config(self.db.home).limits()

    def reserve(self, task: str = "test") -> str:
        return attempts.reserve(
            self.db, task, "slot", REVISION, IMAGE, self.limits, DAEMON
        )

    def launch(self) -> str:
        key = self.reserve()
        attempts.starting(self.db, key)
        attempts.bind(self.db, key, CONTAINER)
        attempts.running(self.db, key)
        return key

    def staged(self) -> tuple[str, dict, dict]:
        key = self.launch()
        terminal = identity(key) | {"exit_code": 1, "outcome": "FAILED"}
        attempts.stage(self.db, key, terminal, body(terminal))
        return key, terminal, identity(key) | {"absent": True}

    def event_count(self) -> int:
        with self.db.read() as conn:
            return conn.execute("SELECT count(*) FROM events").fetchone()[0]

    def test_one_slot_has_one_winner(self) -> None:
        gate = Barrier(6, timeout=10)

        def compete(i: int) -> str | None:
            gate.wait()
            try:
                return self.reserve(f"task-{i}")
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            winners = [key for key in pool.map(compete, range(6)) if key]
        self.assertEqual(len(winners), 1)
        self.assertEqual(snapshot(self.db)["resources"][0]["attempt_id"], winners[0])
        self.assertEqual(attempts.fetch(self.db, winners[0])["phase"], "RESERVED")
        self.assertEqual(self.event_count(), 1)

    def test_admission_requires_fresh_healthy_worker_and_no_drain(self) -> None:
        for stamp in (None, "2000-01-01T00:00:00Z", "2999-01-01T00:00:00Z"):
            with self.subTest(stamp=stamp):
                with self.db.write() as conn:
                    conn.execute("UPDATE workers SET heartbeat_at = ?", (stamp,))
                with self.assertRaises(ValueError):
                    self.reserve()
        for health in ("UNHEALTHY", "UNKNOWN"):
            heartbeat(self.db, "worker", health)
            with self.assertRaises(ValueError):
                self.reserve()
        heartbeat(self.db, "worker")
        drain(self.db, "worker", True)
        with self.assertRaises(ValueError):
            self.reserve()
        drain(self.db, "worker", False)
        with self.db.write() as conn:
            conn.execute("INSERT INTO settings VALUES ('drain', '1')")
        with self.assertRaises(ValueError):
            self.reserve()
        self.assertEqual(self.event_count(), 0)
        self.assertEqual(snapshot(self.db)["capacity"]["free"], 1)

    def test_launch_order_and_container_identity(self) -> None:
        with self.assertRaises(KeyError):
            attempts.fetch(self.db, "f" * 32)
        key = self.reserve()
        self.assertEqual(attempts.fetch(self.db, key)["limits"], self.limits)
        with self.assertRaises(ValueError):
            attempts.bind(self.db, key, CONTAINER)
        attempts.starting(self.db, key)
        with self.assertRaises(ValueError):
            attempts.starting(self.db, key)
        with self.assertRaises(ValueError):
            attempts.running(self.db, key)
        for invalid in (CONTAINER[:12], "G" * 64, CONTAINER.upper()):
            with self.assertRaises(ValueError):
                attempts.bind(self.db, key, invalid)
        attempts.bind(self.db, key, CONTAINER)
        with self.assertRaises(ValueError):
            attempts.bind(self.db, key, "d" * 64)
        attempts.running(self.db, key)
        with self.assertRaises(ValueError):
            attempts.running(self.db, key)
        row = attempts.fetch(self.db, key)
        self.assertEqual(row["container_id"], CONTAINER)
        self.assertEqual(row["phase"], "RUNNING")
        self.assertEqual(self.event_count(), 4)

    def test_cancel_and_hold_survive_restart_without_refund(self) -> None:
        key = self.reserve()
        attempts.starting(self.db, key)
        attempts.cancel(self.db, key)
        attempts.hold(self.db, key, "create uncertain")
        self.db = Database(self.db.home)
        count = self.event_count()
        attempts.cancel(self.db, key)
        attempts.hold(self.db, key, "create uncertain")
        self.assertEqual(self.event_count(), count)
        attempts.bind(self.db, key, CONTAINER)
        row = attempts.fetch(self.db, key)
        self.assertEqual(row["phase"], "HOLD")
        self.assertTrue(row["cancel_requested"])
        self.assertEqual(row["container_id"], CONTAINER)
        with self.assertRaises(ValueError):
            attempts.release(self.db, key, identity(key) | {"absent": True})
        with self.assertRaises(ValueError):
            self.reserve("next")
        self.assertEqual(snapshot(self.db)["capacity"]["held"], 1)

    def test_mismatched_reports_never_stage_or_release(self) -> None:
        key = self.launch()
        terminal = identity(key) | {"exit_code": 0, "outcome": "SUCCEEDED"}
        cleanup = identity(key) | {"absent": True}
        wrong = (
            {"container_id": "d" * 64},
            {"attempt_id": "e" * 32},
            {"daemon_id": "other"},
        )
        for change in (*wrong, {"exit_code": False}, {"outcome": "INVALID"}):
            report = terminal | change
            with self.subTest(report=report), self.assertRaises(ValueError):
                attempts.stage(self.db, key, report, body(report))
        self.assertIsNone(attempts.fetch(self.db, key)["terminal"])
        with self.db.read() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM artifacts").fetchone())
        attempts.stage(self.db, key, terminal, body(terminal))
        for change in (*wrong, {"absent": False}, {"absent": 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                attempts.release(self.db, key, cleanup | change)
        self.assertIsNone(attempts.fetch(self.db, key)["released_at"])
        self.assertEqual(snapshot(self.db)["capacity"]["leased"], 1)

    def test_failed_outcome_is_independent_of_verified_cleanup(self) -> None:
        key, terminal, cleanup = self.staged()
        self.db = Database(self.db.home)
        row = attempts.fetch(self.db, key)
        digest = "sha256:" + sha256(body(terminal)).hexdigest()
        self.assertEqual(row["phase"], "VERIFYING")
        self.assertEqual(row["artifact_digest"], digest)
        self.assertEqual(row["terminal"], terminal)
        self.assertEqual(row["exit_code"], 1)
        self.assertIsNone(row["cleanup"])
        with self.assertRaises(ValueError):
            self.reserve("next")
        attempts.hold(self.db, key, "cleanup uncertain")
        attempts.stage(self.db, key, terminal, body(terminal))
        self.assertEqual(attempts.fetch(self.db, key)["phase"], "HOLD")
        attempts.release(self.db, key, cleanup)
        row = attempts.fetch(self.db, key)
        self.assertEqual(row["phase"], "RELEASED")
        self.assertEqual(row["outcome"], "FAILED")
        self.assertEqual(row["cleanup"], cleanup)
        self.assertIsNotNone(row["released_at"])
        self.assertEqual(snapshot(self.db)["capacity"]["free"], 1)

    def test_unknown_outcome_alone_cannot_refund_slot(self) -> None:
        key = self.launch()
        attempts.hold(self.db, key, "connection lost")
        report = identity(key) | {"exit_code": 0, "outcome": "UNKNOWN"}
        attempts.stage(self.db, key, report, body(report))
        row = attempts.fetch(self.db, key)
        self.assertEqual(row["outcome"], "UNKNOWN")
        self.assertIsNone(row["released_at"])
        with self.assertRaises(ValueError):
            self.reserve("next")

    def test_corrupted_artifact_blocks_release_even_after_restart(self) -> None:
        key, _, cleanup = self.staged()
        with self.db.write() as conn:
            conn.execute(
                "UPDATE artifacts SET body = ? WHERE attempt_id = ?", (b"{}", key)
            )
        self.db = Database(self.db.home)
        with self.assertRaises(ValueError):
            attempts.release(self.db, key, cleanup)
        self.assertIsNone(attempts.fetch(self.db, key)["released_at"])
        with self.assertRaises(ValueError):
            self.reserve("next")

    def test_replays_after_reuse_leave_both_attempts_unchanged(self) -> None:
        key, terminal, cleanup = self.staged()
        attempts.release(self.db, key, cleanup)
        old = attempts.fetch(self.db, key)
        successor = self.reserve("next")
        current = attempts.fetch(self.db, successor)
        count = self.event_count()
        attempts.release(self.db, key, cleanup)
        attempts.stage(self.db, key, terminal, body(terminal))
        conflict = terminal | {"exit_code": 0, "outcome": "SUCCEEDED"}
        with self.assertRaises(ValueError):
            attempts.stage(self.db, key, conflict, body(conflict))
        self.assertEqual(attempts.fetch(self.db, key), old)
        self.assertEqual(attempts.fetch(self.db, successor), current)
        self.assertEqual(snapshot(self.db)["resources"][0]["attempt_id"], successor)
        self.assertEqual(self.event_count(), count)
