"""Recover interrupted local attempts using durable state and a synthetic daemon."""

import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu.execution import attempts, recovery, restart, runner
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database, utcnow
from roplu.state.locking import exclusive
from roplu.workers.inventory import snapshot
from roplu.workers.registry import register
from roplu.execution.workload import demo, revision


class Interrupted(BaseException):
    """Simulate losing the runner before it can handle an error."""


class RecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = Config(Path(folder.name).resolve() / "state")
        self.db = Database(self.cfg.home)
        register(self.db, "node", "worker", "slot")
        self.engine = FakeEngine()

    def submit(self) -> dict:
        return runner.submit(self.db, self.engine, self.cfg, "task", "slot", demo())

    def reserve(self, slot: str = "slot") -> str:
        return attempts.reserve(
            self.db,
            f"task-{slot}",
            slot,
            revision(demo()),
            IMAGE,
            self.cfg.limits(),
            self.engine.daemon_id,
        )

    def restart(self, key: str) -> dict:
        self.db = Database(self.cfg.home)
        return recovery.reconcile(self.db, self.engine, key)

    def assert_held(self, row: dict) -> None:
        self.assertEqual(row["phase"], "HOLD")
        self.assertIsNone(row["released_at"])
        self.assertIsNone(row["cleanup"])
        self.assertEqual(attempts.fetch(self.db, row["id"]), row)

    def test_bounded_pass_can_continue_past_a_held_attempt(self) -> None:
        for slot in ("second", "third"):
            register(self.db, "node", "worker", slot)
        first, second, third = ("1" * 32, "2" * 32, "3" * 32)
        # Equal timestamps, deliberately inserted out of order.
        with patch("roplu.execution.reservations.utcnow", return_value=utcnow()):
            for key, slot in [(second, "second"), (first, "slot"), (third, "third")]:
                method = "create" if key == first else "remove"
                with patch.object(self.engine, method, side_effect=TimeoutError):
                    row = runner.submit(
                        self.db,
                        self.engine,
                        self.cfg,
                        slot,
                        slot,
                        demo(),
                        operation_id=key,
                    )
                self.assert_held(row)
        self.engine.calls.clear()

        def page(**options):
            (result,) = restart.reconcile_pending(self.db, self.engine, 1, **options)
            return result["id"], result["phase"]

        self.assertEqual(page(), (first, "HOLD"))
        self.assertEqual(page(), (first, "HOLD"))
        with exclusive(self.db.home, second):
            self.assertEqual(page(after_id=first), (second, "HOLD"))
        self.db = Database(self.cfg.home)
        self.assertEqual(page(after_id=first), (second, "RELEASED"))
        self.assertEqual(page(after_id=second), (third, "RELEASED"))
        self.assertEqual(
            restart.reconcile_pending(self.db, self.engine, 1, after_id=third), []
        )
        self.assert_held(attempts.fetch(self.db, first))
        self.assertFalse({"create", "start", "stop"}.intersection(self.engine.calls))

    def test_worker_loss_holds_only_affected_attempts_across_restart(self) -> None:
        register(self.db, "node", "other", "other-slot")
        other = self.reserve("other-slot")
        register(self.db, "node", "worker", "extra")
        extra = self.reserve("extra")
        with patch.object(self.engine, "inspect", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                self.submit()
        (cid,) = self.engine.containers
        key = self.engine.containers[cid]["attempt_id"]
        with self.db.write() as conn:
            conn.execute("UPDATE workers SET heartbeat_at=NULL WHERE id='worker'")
        self.assertCountEqual(recovery.mark_lost(self.db, "worker"), [extra, key])
        recovery.mark_lost(self.db, "worker")
        self.db = Database(self.cfg.home)
        self.assertEqual(snapshot(self.db)["capacity"]["held"], 2)
        self.assertEqual(attempts.fetch(self.db, other)["phase"], "RESERVED")
        self.assert_held(attempts.fetch(self.db, extra))
        held = attempts.fetch(self.db, key)
        self.assert_held(held)
        self.assertEqual(held["container_id"], cid)
        closed = self.restart(key)
        # The worker had finished and left its line before contact was lost.
        self.assertEqual(
            (closed["phase"], closed["outcome"]), ("RELEASED", "SUCCEEDED")
        )
        self.assertEqual(self.engine.calls.count("start"), 1)
        self.assert_held(self.restart(extra))

    def test_delayed_create_and_mismatched_identity_cannot_authorize_execution(
        self,
    ) -> None:
        with patch.object(self.engine, "create", side_effect=TimeoutError):
            row = self.submit()
        key = row["id"]
        self.assert_held(self.restart(key))
        cid = self.engine.create(key, self.cfg.limits())
        state = self.engine.containers[cid]
        for field, wrong in (
            ("attempt_id", "f" * 32),
            ("daemon_id", "another"),
            ("container_id", "short"),
        ):
            with (
                self.subTest(field=field),
                patch.object(
                    self.engine,
                    "inspect",
                    return_value=state | {field: wrong, "status": "exited"},
                ),
            ):
                held = self.restart(key)
                self.assert_held(held)
                self.assertIsNone(held["container_id"])
                self.assertIsNone(held["terminal"])
        self.assert_held(self.restart(key))
        self.assert_held(recovery.cancel(self.db, self.engine, key))
        self.assertEqual(self.engine.calls.count("create"), 1)
        self.assertFalse({"start", "remove", "stop"}.intersection(self.engine.calls))

    def test_cancel_before_dispatch_preserves_reservation(self) -> None:
        key = self.reserve()
        for _ in range(2):
            row = recovery.cancel(self.db, self.engine, key)
            self.assertTrue(row["cancel_requested"])
            self.assert_held(row)
        self.assert_held(self.restart(key))
        self.assertFalse(
            {"create", "start", "stop", "remove"}.intersection(self.engine.calls)
        )
        with self.assertRaises(ValueError):
            self.reserve()

    def test_attachment_loss_and_zero_exit_do_not_prove_input_was_consumed(
        self,
    ) -> None:
        def disconnect(key: str) -> None:
            raise OSError("lost attachment")

        self.engine.on_start = disconnect
        row = self.submit()
        self.assert_held(row)
        key = row["id"]
        self.assert_held(self.restart(key))
        self.engine.containers[row["container_id"]].update(status="exited", exit_code=0)
        closed = self.restart(key)
        self.assertEqual((closed["phase"], closed["outcome"]), ("RELEASED", "UNKNOWN"))
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_interrupted_cleanup_requires_same_daemon_and_committed_receipt(
        self,
    ) -> None:
        remove = self.engine.remove

        def interrupt(key: str, cid: str) -> None:
            remove(key, cid)
            raise Interrupted

        with (
            patch.object(self.engine, "remove", side_effect=interrupt),
            self.assertRaises(Interrupted),
        ):
            self.submit()
        key = snapshot(self.db)["resources"][0]["attempt_id"]
        staged = attempts.fetch(self.db, key)
        self.assertTrue(staged["artifact_digest"])
        before = self.engine.calls.copy()
        with patch.object(self.engine, "daemon_id", "replacement"):
            self.assert_held(self.restart(key))
        self.assertEqual(self.engine.calls, before)
        closed = self.restart(key)
        self.assertEqual(closed["phase"], "RELEASED")
        self.assertEqual(closed["artifact_digest"], staged["artifact_digest"])
        self.assertEqual(closed["terminal"], staged["terminal"])
        self.assertEqual(self.restart(key), closed)
        self.assertEqual(self.engine.calls.count("remove"), 1)
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_late_cancel_and_reconcile_leave_successor_untouched(self) -> None:
        closed = self.submit()
        successor = self.reserve()
        before = attempts.fetch(self.db, successor)
        calls = self.engine.calls.copy()
        for operation in (recovery.cancel, recovery.reconcile):
            self.assertEqual(operation(self.db, self.engine, closed["id"]), closed)
        self.assertEqual(attempts.fetch(self.db, successor), before)
        self.assertEqual(snapshot(self.db)["resources"][0]["attempt_id"], successor)
        self.assertEqual(self.engine.calls, calls)

    def test_busy_runner_retains_cleanup_while_cancel_stops_live_attach(self) -> None:
        def attached(key: str) -> None:
            peer = Database(self.cfg.home)
            before = attempts.fetch(peer, key)
            self.assertEqual(recovery.reconcile(peer, self.engine, key), before)
            cid = before["container_id"]
            with patch.object(
                self.engine,
                "inspect",
                return_value=self.engine.containers[cid] | {"attempt_id": "f" * 32},
            ):
                recovery.cancel(peer, self.engine, key)
            self.assertTrue(attempts.fetch(peer, key)["cancel_requested"])
            self.assertNotIn("stop", self.engine.calls)
            recovery.cancel(peer, self.engine, key)
            recovery.cancel(peer, self.engine, key)
            self.assertEqual(self.engine.calls.count("stop"), 1)
            self.assertNotIn("remove", self.engine.calls)
            self.assertIsNone(attempts.fetch(peer, key)["released_at"])

        self.engine.on_start = attached
        row = self.submit()
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "CANCELLED"))
        self.assertEqual(self.engine.calls.count("remove"), 1)
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_cancellation_during_the_check_stops_the_container(self) -> None:
        def detach(key: str) -> None:
            raise OSError("disconnected")

        self.engine.on_start = detach
        key = self.submit()["id"]
        inspect = self.engine.inspect

        def cancelled_meanwhile(*args) -> dict | None:
            attempts.cancel(self.db, key)
            return inspect(*args)

        with patch.object(self.engine, "inspect", side_effect=cancelled_meanwhile):
            closed = self.restart(key)
        self.assertEqual(
            (closed["phase"], closed["outcome"], closed["exit_code"]),
            ("RELEASED", "CANCELLED", 137),
        )
        self.assertEqual(self.engine.calls.count("stop"), 1)

    def test_owner_honors_a_cancellation_from_just_before_its_unlock(self) -> None:
        inspect, requests = self.engine.inspect, []

        def unreachable_at_first(*args) -> dict | None:
            if not requests:
                raise RuntimeError
            return inspect(*args)

        @contextmanager
        def cancelled_at_the_end(home: Path, key: str) -> Iterator[None]:
            with exclusive(home, key):
                yield
                # The owner has read the attempt for the last time under this lock.
                if not requests:
                    row = recovery.cancel(Database(home), self.engine, key)
                    requests.append((row["phase"], row["cancel_requested"]))

        for owner in (runner, recovery):
            requests.clear()
            with (
                self.subTest(owner=owner.__name__),
                patch.object(self.engine, "inspect", side_effect=unreachable_at_first),
            ):
                held = self.submit() if owner is recovery else None
                with patch.object(owner, "exclusive", cancelled_at_the_end):
                    closed = self.restart(held["id"]) if held else self.submit()
                self.assertEqual(requests, [("HOLD", 1)])
                self.assertEqual(
                    (closed["phase"], closed["outcome"]), ("RELEASED", "CANCELLED")
                )

    def test_lost_stop_response_cannot_release_a_running_attempt(self) -> None:
        def detach(key: str) -> None:
            raise OSError("disconnected")

        self.engine.on_start = detach
        row = self.submit()
        key = row["id"]
        with patch.object(self.engine, "stop", side_effect=TimeoutError):
            pending = recovery.cancel(self.db, self.engine, key)
        self.assertTrue(pending["cancel_requested"])
        self.assert_held(pending)
        self.assertNotIn("remove", self.engine.calls)
        self.engine.containers[row["container_id"]].update(
            status="exited", exit_code=137
        )
        closed = self.restart(key)
        self.assertEqual(
            (closed["phase"], closed["outcome"]), ("RELEASED", "CANCELLED")
        )
        self.assertEqual(self.engine.calls.count("start"), 1)
        self.assertEqual(self.engine.calls.count("remove"), 1)
