"""Exercise the operator path across lost create and removal replies without Docker."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu.evidence import artifacts, records
from roplu.execution import attempts, recovery, restart
from roplu import cli
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.state.locking import exclusive
from roplu.workers.registry import register


class CreatedEngine(FakeEngine):
    """Optional backend operations for proven, never-started containers."""

    def verify_created(self, attempt_id: str, container_id: str) -> None:
        self.calls.append("verify_created")
        state = self._owned(attempt_id, container_id)
        if (
            state["status"] != "created"
            or state["exit_code"]
            or state.get("started_at")
        ):
            raise RuntimeError("unconfirmed creation")

    def discard_created(self, attempt_id: str, container_id: str) -> None:
        self.calls.append("discard_created")
        self.verify_created(attempt_id, container_id)
        del self.containers[container_id]


class WithdrawalRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = Database(root / "state")
        self.engine = CreatedEngine()
        self.limits = Config(self.db.home).limits()
        register(self.db, "node", "worker", "slot")
        self.key = self.reserve()

    def reserve(self) -> str:
        return attempts.reserve(
            self.db, "task", "slot", "a" * 40, IMAGE, self.limits, self.engine.daemon_id
        )

    def create(self) -> str:
        attempts.starting(self.db, self.key)
        cid = self.engine.create(self.key, self.limits)
        attempts.bind(self.db, self.key, cid)
        return cid

    def withdraw(self) -> dict:
        return recovery.withdraw(self.db, self.key, lambda: self.engine)

    def assert_pending(self) -> dict:
        row = attempts.fetch(self.db, self.key)
        self.assertIn(row["phase"], ("HOLD", "VERIFYING"))
        self.assertIsNone(row["cleanup"])
        self.assertIsNone(row["released_at"])
        with self.assertRaises(ValueError):
            self.reserve()
        return row

    def assert_released(self, row: dict, cid: str) -> None:
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "CANCELLED"))
        self.assertIsNone(row["exit_code"])
        identity = dict(
            attempt_id=self.key, container_id=cid, daemon_id=self.engine.daemon_id
        )
        self.assertEqual(row["cleanup"], identity | {"absent": True})
        self.assertEqual(
            row["terminal"],
            identity | {"outcome": "CANCELLED", "non_execution": "NEVER_STARTED"},
        )
        record = records.attempt_record(self.db, self.key)
        self.assertTrue(records.verify_record(record))
        kinds = [event["kind"] for event in record["events"]]
        for kind in ("BOUND", "WITHDRAWN", "RELEASED"):
            self.assertEqual(kinds.count(kind), 1)
        self.assertNotIn("RUNNING", kinds)
        self.assertNotIn(cid, self.engine.containers)
        self.assertFalse({"start", "stop", "remove"}.intersection(self.engine.calls))

    def test_cli_does_not_claim_prior_execution_was_withdrawn(self) -> None:
        cid = self.create()
        attempts.running(self.db, self.key)
        self.engine.start(cid, b"{}", 30)
        closed = recovery.reconcile(self.db, self.engine, self.key)
        self.assertEqual(closed["phase"], "RELEASED")
        with (
            patch.object(cli, "Docker", side_effect=AssertionError),
            redirect_stderr(io.StringIO()),
        ):
            code = cli.main(
                ["--home", str(self.db.home), "--json", "withdraw", self.key]
            )
        self.assertEqual(code, 2)
        self.assertEqual(attempts.fetch(self.db, self.key), closed)

    def test_cli_withdraws_before_dispatch_and_replays_without_docker(self) -> None:
        attempts.hold(self.db, self.key, "dispatch lock unavailable")
        with patch.object(cli, "Docker", side_effect=AssertionError) as docker:
            for _ in range(2):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = cli.main(
                        ["--home", str(self.db.home), "--json", "withdraw", self.key]
                    )
                self.assertEqual(code, 0, err.getvalue())
                row = json.loads(out.getvalue())
                self.assertEqual(row, attempts.fetch(self.db, self.key))
                self.assertEqual(row["terminal"]["non_execution"], "NOT_DISPATCHED")
                self.assertIsNone(row["cleanup"])
                self.assertEqual(row["phase"], "RELEASED")
            docker.assert_not_called()

    def test_lost_create_waits_for_positive_identity_and_explicit_withdrawal(
        self,
    ) -> None:
        attempts.starting(self.db, self.key)
        attempts.hold(self.db, self.key, "dispatch unconfirmed")
        with self.assertRaises(ValueError):
            self.withdraw()
        self.assertIsNone(self.assert_pending()["terminal"])
        cid = self.engine.create(self.key, self.limits)
        state = self.engine.containers[cid]
        with patch.object(
            self.engine, "inspect", return_value=state | {"attempt_id": "f" * 32}
        ):
            with self.assertRaises(ValueError):
                self.withdraw()
        self.assertIsNone(self.assert_pending()["container_id"])
        observed = recovery.reconcile(self.db, self.engine, self.key)
        self.assertEqual(observed["container_id"], cid)
        self.assertIsNone(observed["terminal"])
        self.assertNotIn("discard_created", self.engine.calls)
        self.assert_released(self.withdraw(), cid)
        self.assertEqual(self.engine.calls.count("create"), 1)

    def test_lost_create_is_discovered_and_bound_by_withdrawal(self) -> None:
        attempts.starting(self.db, self.key)
        cid = self.engine.create(self.key, self.limits)
        self.db = Database(self.db.home)
        self.assert_released(self.withdraw(), cid)
        self.assertEqual(self.engine.calls.count("create"), 1)

    def test_cancellation_during_a_failed_lookup_gets_a_second_look(self) -> None:
        attempts.starting(self.db, self.key)
        cid = self.engine.create(self.key, self.limits)
        attempts.hold(self.db, self.key, "dispatch unconfirmed")
        rival, inspect = Database(self.db.home), self.engine.inspect

        def lose_reply(key: str, container_id: str | None) -> dict | None:
            if attempts.fetch(rival, key)["cancel_requested"]:
                return inspect(key, container_id)
            recovery.cancel(rival, self.engine, key)
            raise OSError("disconnected")

        with patch.object(self.engine, "inspect", side_effect=lose_reply):
            row = recovery.reconcile(self.db, self.engine, self.key)
        # The first look failed. Only the second one can name the container.
        self.assertEqual((row["container_id"], row["cancel_requested"]), (cid, 1))
        self.assertIsNone(self.assert_pending()["terminal"])
        self.assert_released(self.withdraw(), cid)

    def test_lock_or_prior_start_authorization_prevents_engine_access(self) -> None:
        self.create()
        before = self.engine.calls.copy()
        with exclusive(self.db.home, self.key), self.assertRaises(BlockingIOError):
            self.withdraw()
        attempts.running(self.db, self.key)
        attempts.hold(self.db, self.key, "start response lost")
        with self.assertRaises(ValueError):
            self.withdraw()
        self.assertIsNone(self.assert_pending()["terminal"])
        self.assertEqual(self.engine.calls, before)

    def test_wrong_daemon_or_inconclusive_state_cannot_be_discarded(self) -> None:
        cid = self.create()
        with (
            patch.object(self.engine, "daemon_id", "other"),
            self.assertRaises(RuntimeError),
        ):
            self.withdraw()
        self.assertNotIn("inspect", self.engine.calls)
        with (
            patch.object(self.engine, "inspect", return_value=None),
            self.assertRaises(ValueError),
        ):
            self.withdraw()
        for change in (
            {"status": "running"},
            {"status": "exited"},
            {"exit_code": 1},
            {"started_at": "2026-01-01T00:00:00Z"},
            {"attempt_id": "f" * 32},
        ):
            with (
                self.subTest(change=change),
                patch.dict(self.engine.containers[cid], change),
            ):
                with self.assertRaises((ValueError, RuntimeError)):
                    self.withdraw()
                self.assertIsNone(self.assert_pending()["terminal"])
                self.assertNotIn("discard_created", self.engine.calls)
        self.assertIn(cid, self.engine.containers)

    def test_generic_backend_without_creation_proof_keeps_hold(self) -> None:
        self.create()
        with self.assertRaises(ValueError):
            recovery.withdraw(self.db, self.key, FakeEngine)
        self.assertIsNone(self.assert_pending()["terminal"])

    def test_interruption_before_removal_resumes_after_rechecking_staged_bytes(
        self,
    ) -> None:
        cid = self.create()
        with (
            patch.object(self.engine, "discard_created", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.withdraw()
        self.db = Database(self.db.home)
        staged = self.assert_pending()
        self.assertEqual(staged["phase"], "VERIFYING")
        body = artifacts.read_bytes(self.db, self.key)
        self.assertEqual(json.loads(body)["non_execution"], "NEVER_STARTED")
        self.assertIn(cid, self.engine.containers)
        with self.db.write() as conn:
            conn.execute("UPDATE artifacts SET body=?", (b"other",))
        held = recovery.reconcile(self.db, self.engine, self.key)
        self.assertEqual(held["phase"], "HOLD")
        self.assertIn(cid, self.engine.containers)
        self.assertNotIn("discard_created", self.engine.calls)
        with self.db.write() as conn:
            conn.execute("UPDATE artifacts SET body=?", (body,))
        (closed,) = restart.reconcile_pending(self.db, self.engine)
        self.assert_released(closed, cid)
        self.assertEqual(closed["artifact_digest"], staged["artifact_digest"])

    def test_lost_removal_reply_requires_original_daemon_without_second_discard(
        self,
    ) -> None:
        cid = self.create()
        discard = self.engine.discard_created

        def lose_reply(key: str, container_id: str) -> None:
            self.assertEqual(
                self.assert_pending()["terminal"]["non_execution"], "NEVER_STARTED"
            )
            discard(key, container_id)
            raise TimeoutError

        with (
            patch.object(self.engine, "discard_created", side_effect=lose_reply),
            self.assertRaises(TimeoutError),
        ):
            self.withdraw()
        self.db = Database(self.db.home)
        staged = self.assert_pending()
        self.assertNotIn(cid, self.engine.containers)
        with patch.object(self.engine, "daemon_id", "different"):
            self.assertEqual(recovery.reconcile(self.db, self.engine, self.key), staged)
        closed = recovery.reconcile(self.db, self.engine, self.key)
        self.assert_released(closed, cid)
        self.assertEqual(closed["artifact_digest"], staged["artifact_digest"])
        self.assertEqual(self.engine.calls.count("discard_created"), 1)
        successor = self.reserve()
        with patch.object(cli, "_docker", side_effect=AssertionError):
            self.assertEqual(recovery.withdraw(self.db, self.key, cli._docker), closed)
        self.assertEqual(attempts.fetch(self.db, successor)["phase"], "RESERVED")

    def test_staged_receipt_cannot_override_changed_live_state(self) -> None:
        cid = self.create()
        with (
            patch.object(self.engine, "discard_created"),
            self.assertRaises(RuntimeError),
        ):
            self.withdraw()
        staged = self.assert_pending()
        self.assertEqual(staged["terminal"]["non_execution"], "NEVER_STARTED")
        self.engine.containers[cid]["status"] = "running"
        self.assertEqual(recovery.reconcile(self.db, self.engine, self.key), staged)
        self.assertIn(cid, self.engine.containers)
        self.assertFalse(
            {"stop", "remove", "discard_created"}.intersection(self.engine.calls)
        )
