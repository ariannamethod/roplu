"""Race independent SQLite clients against a shared synthetic engine."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu.execution import attempts, recovery, runner
from roplu.state.config import Config
from roplu.state.db import Database
from roplu.workers.inventory import snapshot
from roplu.workers.registry import register
from roplu.execution.workload import demo


def disconnect(attempt_id: str) -> None:
    raise OSError("lost attachment")


class ConcurrentHandoffTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = Config(Path(folder.name).resolve() / "state")
        db = Database(self.cfg.home)
        for slot in ("a", "b"):
            register(db, "node", "worker", slot)
        self.engine = FakeEngine()
        # Leave any admitted submission running even if its peer arrives late.
        self.engine.on_start = disconnect
        self.payload = demo()

    def submit(self, db: Database, slot: str) -> dict:
        return runner.submit(db, self.engine, self.cfg, "task", slot, self.payload)

    def test_identical_submissions_hold_only_one_slot_after_restart(self) -> None:
        gate = Barrier(2, timeout=10)

        def compete(slot: str) -> dict | None:
            db = Database(self.cfg.home)
            gate.wait()
            try:
                return self.submit(db, slot)
            except ValueError as exc:
                self.assertIn("already active", str(exc))
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, ("a", "b"), timeout=20))
        self.assertEqual(results.count(None), 1)
        (winner,) = (row for row in results if row is not None)
        self.assertEqual(winner["phase"], "HOLD")
        self.assertEqual(self.engine.calls, ["create", "start"])

        restored = Database(self.cfg.home)
        key = winner["id"]
        self.assertEqual(attempts.fetch(restored, key), winner)
        other = "b" if winner["resource_id"] == "a" else "a"
        with self.assertRaisesRegex(ValueError, "already active"):
            self.submit(restored, other)
        self.assertEqual(self.engine.calls, ["create", "start"])
        owners = {r["id"]: r["attempt_id"] for r in snapshot(restored)["resources"]}
        self.assertEqual(owners, {winner["resource_id"]: key, other: None})
        with restored.read() as conn:
            self.assertEqual(
                conn.execute("SELECT count(*) FROM attempts").fetchone()[0], 1
            )
            rows = conn.execute("SELECT attempt_id FROM events WHERE kind='RESERVED'")
            self.assertEqual([row[0] for row in rows], [key])

    def test_busy_reconciliation_and_late_replay_preserve_successor(self) -> None:
        owner, peer = Database(self.cfg.home), Database(self.cfg.home)
        held = self.submit(owner, "a")
        key = held["id"]
        self.engine.containers[held["container_id"]].update(status="exited")
        removing, resume = Event(), Event()
        remove = self.engine.remove

        def pause_before_removal(attempt_id: str, container_id: str) -> None:
            removing.set()
            self.assertTrue(resume.wait(10))
            remove(attempt_id, container_id)

        with (
            patch.object(self.engine, "remove", side_effect=pause_before_removal),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            closing = pool.submit(recovery.reconcile, owner, self.engine, key)
            try:
                self.assertTrue(removing.wait(10))
                staged = attempts.fetch(peer, key)
                self.assertEqual(staged["phase"], "VERIFYING")
                calls = self.engine.calls.copy()
                self.assertEqual(recovery.reconcile(peer, self.engine, key), staged)
                self.assertEqual(self.engine.calls, calls)
                with self.assertRaisesRegex(ValueError, "already active"):
                    self.submit(peer, "b")
            finally:
                resume.set()
            closed = closing.result(timeout=10)

        self.assertEqual((closed["phase"], closed["outcome"]), ("RELEASED", "UNKNOWN"))
        self.assertEqual(self.engine.calls.count("remove"), 1)
        successor = self.submit(peer, "b")
        self.assertEqual(successor["phase"], "HOLD")
        self.assertNotEqual(successor["id"], key)
        calls = self.engine.calls.copy()
        for operation in (recovery.cancel, recovery.reconcile):
            self.assertEqual(operation(owner, self.engine, key), closed)
        self.assertEqual(self.engine.calls, calls)
        self.assertEqual(attempts.fetch(owner, successor["id"]), successor)
