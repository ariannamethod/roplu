"""Run the local lifecycle against real state and deterministic observations."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu.execution import attempts, runner
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.inventory import snapshot
from roplu.state.locking import exclusive
from roplu.workers.registry import register
from roplu.execution.workload import demo, revision


class RunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = Config(Path(folder.name).resolve() / "state", timeout_s=7)
        self.db = Database(self.cfg.home)
        register(self.db, "node", "worker", "slot")
        self.engine = FakeEngine()
        self.payload = demo()

    def submit(self) -> dict:
        return runner.submit(
            self.db, self.engine, self.cfg, "task", "slot", self.payload
        )

    def assert_held(self, row: dict) -> None:
        self.assertEqual(row["phase"], "HOLD")
        self.assertIsNone(row["cleanup"])
        self.assertIsNone(row["released_at"])
        self.assertEqual(snapshot(self.db)["capacity"]["held"], 1)
        with self.assertRaises(ValueError):
            self.submit()
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_success_persists_identity_before_start_and_artifact_before_cleanup(
        self,
    ) -> None:
        def check_start(key: str) -> None:
            row = attempts.fetch(self.db, key)
            self.assertEqual(row["phase"], "RUNNING")
            self.assertIn(row["container_id"], self.engine.containers)
            with self.assertRaises(BlockingIOError), exclusive(self.db.home, key):
                self.fail("attempt was unlocked during dispatch")

        remove = self.engine.remove

        def check_remove(key: str, cid: str) -> None:
            staged = attempts.fetch(self.db, key)
            self.assertEqual(staged["phase"], "VERIFYING")
            self.assertEqual(staged["terminal"]["exit_code"], 0)
            self.assertIsNone(staged["cleanup"])
            with self.db.read() as conn:
                body = conn.execute(
                    "SELECT body FROM artifacts WHERE attempt_id=?", (key,)
                ).fetchone()[0]
            self.assertEqual(staged["artifact_digest"], revision(body))
            artifact = json.loads(body)
            for value in (key, IMAGE, revision(self.payload), "SUCCEEDED"):
                self.assertIn(value, artifact.values())
            remove(key, cid)

        self.engine.on_start = check_start
        with (
            patch.object(self.engine, "remove", side_effect=check_remove),
            patch.object(self.engine, "start", wraps=self.engine.start) as start,
        ):
            row = self.submit()
        start.assert_called_once_with(
            row["container_id"], self.payload, self.cfg.timeout_s
        )
        self.assertEqual(row["phase"], "RELEASED")
        self.assertEqual(row["outcome"], "SUCCEEDED")
        self.assertEqual(self.engine.calls[-2:], ["remove", "inspect"])
        self.assertEqual(snapshot(self.db)["capacity"]["free"], 1)

    def test_lost_ack_blocks_matching_work_on_another_slot_across_restart(self) -> None:
        register(self.db, "node", "worker", "other")
        with patch.object(self.engine, "inspect", side_effect=RuntimeError("lost")):
            held = self.submit()
        self.assertEqual(held["phase"], "HOLD")
        restored = Database(self.db.home)
        with self.assertRaisesRegex(ValueError, "already active"):
            runner.submit(
                restored, self.engine, self.cfg, "task", "other", self.payload
            )
        self.assertEqual(self.engine.calls.count("start"), 1)
        with exclusive(restored.home, held["id"]):
            self.assertEqual(
                runner.finish(restored, self.engine, held["id"])["phase"], "RELEASED"
            )
        repeat = runner.submit(
            restored, self.engine, self.cfg, "task", "other", self.payload
        )
        self.assertEqual(repeat["phase"], "RELEASED")
        self.assertNotEqual(repeat["id"], held["id"])

    def test_failed_test_can_release_after_cleanup(self) -> None:
        self.engine.exit_code = 9
        row = self.submit()
        self.assertEqual(
            (row["phase"], row["outcome"], row["exit_code"]), ("RELEASED", "FAILED", 9)
        )
        self.assertTrue(row["cleanup"]["absent"])

    def test_timeout_stops_and_observes_exit(self) -> None:
        self.engine.timeout = True
        row = self.submit()
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "TIMEOUT"))
        self.assertEqual(row["exit_code"], 137)
        self.assertIn(
            "inspect",
            self.engine.calls[
                self.engine.calls.index("stop") + 1 : self.engine.calls.index("remove")
            ],
        )

    def test_cancellation_during_start_overrides_zero_exit(self) -> None:
        self.engine.on_start = lambda key: attempts.cancel(self.db, key)
        row = self.submit()
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "CANCELLED"))
        self.assertTrue(row["cancel_requested"])
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_untrusted_owner_never_reaches_removal(self) -> None:
        inspect = self.engine.inspect

        def wrong_owner(attempt_id: str, container_id: str | None) -> dict | None:
            observed = inspect(attempt_id, container_id)
            if observed and observed["status"] == "exited":
                observed["attempt_id"] = "f" * 32
            return observed

        with patch.object(self.engine, "inspect", side_effect=wrong_owner):
            row = self.submit()
        self.assert_held(row)
        self.assertIsNone(row["terminal"])
        self.assertNotIn("remove", self.engine.calls)

    def test_lost_observation_is_neither_exit_nor_absence(self) -> None:
        with patch.object(
            self.engine, "inspect", side_effect=RuntimeError("private detail")
        ):
            row = self.submit()
        self.assert_held(row)
        self.assertNotIn("private detail", str(row))
        self.assertIsNone(row["artifact_digest"])
        self.assertNotIn("remove", self.engine.calls)

    def test_disappearance_without_terminal_evidence_holds_slot(self) -> None:
        self.engine.on_start = lambda key: self.engine.containers.clear()
        row = self.submit()
        self.assert_held(row)
        self.assertIsNone(row["terminal"])

    def test_remove_acknowledgment_does_not_prove_absence(self) -> None:
        with patch.object(self.engine, "remove") as remove:
            row = self.submit()
        remove.assert_called_once_with(row["id"], row["container_id"])
        self.assert_held(row)
        self.assertTrue(row["artifact_digest"])
        self.assertIn(row["container_id"], self.engine.containers)

    def test_recheck_after_lost_cleanup_observation_never_restarts(self) -> None:
        inspect = self.engine.inspect

        def lose_cleanup(attempt_id: str, container_id: str | None) -> dict | None:
            if "remove" in self.engine.calls:
                raise RuntimeError("observation lost")
            return inspect(attempt_id, container_id)

        with patch.object(self.engine, "inspect", side_effect=lose_cleanup):
            row = self.submit()
        self.assert_held(row)
        self.assertTrue(row["artifact_digest"])
        self.assertFalse(self.engine.containers)
        restored = Database(self.db.home)
        with exclusive(restored.home, row["id"]):
            closed = runner.finish(restored, self.engine, row["id"])
        self.assertEqual(closed["phase"], "RELEASED")
        self.assertEqual(closed["artifact_digest"], row["artifact_digest"])
        self.assertEqual(self.engine.calls.count("start"), 1)
        self.assertEqual(self.engine.calls.count("remove"), 1)

    def test_daemon_change_after_removal_invalidates_absence(self) -> None:
        remove = self.engine.remove

        def replace_daemon(attempt_id: str, container_id: str) -> None:
            remove(attempt_id, container_id)
            self.engine.daemon_id = "replacement"

        with patch.object(self.engine, "remove", side_effect=replace_daemon):
            row = self.submit()
        self.assert_held(row)
        self.assertTrue(row["artifact_digest"])
        self.assertFalse(self.engine.containers)
