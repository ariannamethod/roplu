"""Exercise crash boundaries and late observations against real local state."""

import json
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.execution import attempts
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.inventory import snapshot
from roplu.state.locking import exclusive
from roplu.workers.registry import register


class LifecycleReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name).resolve() / "state")
        register(self.db, "node", "worker", "slot")
        self.key = self.reserve()

    def reserve(self) -> str:
        return attempts.reserve(
            self.db,
            "same-task",
            "slot",
            "a" * 40,
            IMAGE,
            Config(self.db.home).limits(),
            "daemon",
        )

    def start(self, key: str, container: str) -> tuple[dict, bytes, dict]:
        attempts.starting(self.db, key)
        attempts.bind(self.db, key, container)
        attempts.running(self.db, key)
        identity = {"attempt_id": key, "container_id": container, "daemon_id": "daemon"}
        terminal = identity | {"outcome": "SUCCEEDED", "exit_code": 0}
        artifact = json.dumps(
            {"terminal": terminal, "input_revision": "a" * 40}
        ).encode()
        return terminal, artifact, identity | {"absent": True}

    def test_lock_contends_across_processes_and_survives_exception(self) -> None:
        contender = """
import sys
from pathlib import Path
from roplu.state.locking import exclusive

try:
    with exclusive(Path(sys.argv[1]), sys.argv[2]):
        print("acquired")
except BlockingIOError:
    print("busy")
"""

        def compete(key: str) -> str:
            result = subprocess.run(
                [sys.executable, "-c", contender, str(self.db.home), key],
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            )
            return result.stdout.strip()

        with (
            self.assertRaisesRegex(RuntimeError, "interrupted"),
            exclusive(self.db.home, self.key),
        ):
            self.assertEqual(compete(self.key), "busy")
            self.assertEqual(compete("f" * 32), "acquired")
            self.assertEqual(compete(self.key), "busy")
            raise RuntimeError("interrupted")
        self.assertEqual(compete(self.key), "acquired")
        with self.assertRaises(ValueError):
            self.reserve()

    def test_stale_observations_cannot_complete_reused_slot(self) -> None:
        terminal, body, cleanup = self.start(self.key, "b" * 64)
        attempts.stage(self.db, self.key, terminal, body)
        attempts.release(self.db, self.key, cleanup)
        current = self.reserve()
        report, artifact, _ = self.start(current, "c" * 64)
        with self.assertRaises(ValueError):
            attempts.stage(self.db, current, terminal, body)
        attempts.stage(self.db, current, report, artifact)
        before = attempts.fetch(self.db, current)
        with self.assertRaises(ValueError):
            attempts.release(self.db, current, cleanup)
        attempts.cancel(self.db, self.key)
        attempts.hold(self.db, self.key, "late failure")
        self.assertEqual(attempts.fetch(self.db, current), before)
        self.assertEqual(attempts.fetch(self.db, self.key)["phase"], "RELEASED")
        self.assertEqual(snapshot(self.db)["resources"][0]["attempt_id"], current)

    def test_event_failure_rolls_back_artifact_and_release_across_restart(self) -> None:
        terminal, body, cleanup = self.start(self.key, "b" * 64)
        with self.db.write() as conn:
            conn.execute("""CREATE TRIGGER reject_event BEFORE INSERT ON events
                WHEN NEW.kind IN ('VERIFYING', 'RELEASED')
                BEGIN SELECT RAISE(ABORT, 'missing event'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "missing event"):
            attempts.stage(self.db, self.key, terminal, body)
        self.db = Database(self.db.home)
        self.assertEqual(attempts.fetch(self.db, self.key)["phase"], "RUNNING")
        with self.db.write() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM artifacts").fetchone())
            conn.execute("DROP TRIGGER reject_event")
            conn.execute("""CREATE TRIGGER reject_event BEFORE INSERT ON events
                WHEN NEW.kind = 'RELEASED'
                BEGIN SELECT RAISE(ABORT, 'missing event'); END""")
        attempts.stage(self.db, self.key, terminal, body)
        staged = attempts.fetch(self.db, self.key)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "missing event"):
            attempts.release(self.db, self.key, cleanup)
        self.db = Database(self.db.home)
        self.assertEqual(attempts.fetch(self.db, self.key), staged)
        with self.assertRaises(ValueError):
            self.reserve()
        with self.db.write() as conn:
            conn.execute("DROP TRIGGER reject_event")
        attempts.release(self.db, self.key, cleanup)
        self.assertEqual(snapshot(self.db)["capacity"]["free"], 1)

    def test_recovery_preserves_hold_until_evidence_and_rechecks_worker_on_reuse(
        self,
    ) -> None:
        terminal, body, cleanup = self.start(self.key, "b" * 64)
        attempts.hold(self.db, self.key, "connection lost")
        with self.db.write() as conn:
            conn.execute("UPDATE workers SET heartbeat_at = NULL")
        self.db = Database(self.db.home)
        for restart in (attempts.starting, attempts.running):
            with self.assertRaises(ValueError):
                restart(self.db, self.key)
        self.assertEqual(snapshot(self.db)["capacity"]["held"], 1)
        attempts.stage(self.db, self.key, terminal, body)
        self.assertEqual(attempts.fetch(self.db, self.key)["phase"], "VERIFYING")
        attempts.release(self.db, self.key, cleanup)
        self.assertEqual(snapshot(self.db)["capacity"]["free"], 1)
        with self.assertRaises(ValueError):
            self.reserve()

    def test_container_requires_prior_dispatch_and_exclusive_binding(self):
        register(self.db, "node", "worker", "other")
        other = attempts.reserve(
            self.db,
            "task",
            "other",
            "a" * 40,
            IMAGE,
            Config(self.db.home).limits(),
            "daemon",
        )
        attempts.hold(self.db, self.key, "not dispatched")
        with self.assertRaises(ValueError):
            attempts.bind(self.db, self.key, "d" * 64)
        self.start(other, "b" * 64)
        register(self.db, "node", "worker", "third")
        third = attempts.reserve(
            self.db,
            "third-task",
            "third",
            "a" * 40,
            IMAGE,
            Config(self.db.home).limits(),
            "daemon",
        )
        attempts.starting(self.db, third)
        with self.assertRaises(ValueError):
            attempts.bind(self.db, third, "b" * 64)
