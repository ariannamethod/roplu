"""Run the local lifecycle against real state and deterministic observations."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu.execution import attempts, recovery, runner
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

    def assert_released(self, row: dict, outcome: str, code: int) -> None:
        self.assertEqual(
            (row["phase"], row["outcome"], row["exit_code"]),
            ("RELEASED", outcome, code),
        )
        self.assertTrue(row["cleanup"]["absent"])
        self.assertEqual(snapshot(self.db)["capacity"]["held"], 0)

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
        self.engine.exit_code = 1
        row = self.submit()
        self.assertEqual(
            (row["phase"], row["outcome"], row["exit_code"]), ("RELEASED", "FAILED", 1)
        )
        self.assertTrue(row["cleanup"]["absent"])

    def test_only_worker_codes_decide_an_outcome_and_every_code_releases(self) -> None:
        for code, outcome in (
            (0, "SUCCEEDED"),
            (1, "FAILED"),
            (124, "TIMEOUT"),
            (2, "UNKNOWN"),  # The worker has no result, for example a rejected input.
            (125, "UNKNOWN"),  # Docker could not run the container.
            (137, "UNKNOWN"),  # SIGKILL
            (143, "UNKNOWN"),  # SIGTERM, for example from an engine shutdown.
            (255, "UNKNOWN"),  # Written by an engine that recovered from a crash.
        ):
            with self.subTest(code=code):
                self.engine.exit_code = code
                self.assert_released(self.submit(), outcome, code)

    def test_no_other_code_decides_an_outcome(self) -> None:
        watched = {"cancel_requested": 0, "reason": None, "phase": "RUNNING"}
        held = {**watched, "phase": "HOLD", "reason": "recovery unconfirmed"}

        def outcomes(attempt: dict, trusted: bool) -> dict[int, str]:
            found = {
                code: runner._outcome(attempt, False, code, trusted)
                for code in range(256)
            }
            return {code: name for code, name in found.items() if name != "UNKNOWN"}

        self.assertEqual(
            outcomes(watched, True), {0: "SUCCEEDED", 1: "FAILED", 124: "TIMEOUT"}
        )
        self.assertEqual(outcomes(watched, False), {})
        self.assertEqual(outcomes(held, True), {})

    def test_lost_dispatch_stays_unknown_even_with_a_worker_code(self) -> None:
        for code in (0, 1, 124):
            with self.subTest(code=code):
                self.engine.exit_code = code
                start = self.engine.start

                def lose_reply(*args) -> None:
                    start(*args)
                    raise RuntimeError("connection lost")

                with patch.object(self.engine, "start", side_effect=lose_reply):
                    held = self.submit()
                self.assertEqual(
                    (held["phase"], held["reason"]), ("HOLD", "dispatch unconfirmed")
                )
                row = recovery.reconcile(self.db, self.engine, held["id"])
                self.assert_released(row, "UNKNOWN", code)

    def test_unwatched_end_is_unknown_whatever_code_the_engine_reports(self) -> None:
        """An engine that lost a container in a crash can later report 0 for it."""
        for code in (0, 1, 124, 255):
            with self.subTest(code=code):
                self.engine.exit_code = code
                with patch.object(self.engine, "inspect", side_effect=RuntimeError):
                    held = self.submit()
                self.assertEqual(
                    (held["phase"], held["reason"]),
                    ("HOLD", "terminal or cleanup unconfirmed"),
                )
                row = recovery.reconcile(self.db, self.engine, held["id"])
                self.assert_released(row, "UNKNOWN", code)

    def test_engine_that_invents_exit_codes_cannot_decide_an_outcome(self) -> None:
        invents = patch.object(
            self.engine, "misreports_crash", create=True, return_value=True
        )
        for code in (0, 1, 124):
            with self.subTest(code=code), invents:
                self.engine.exit_code = code
                self.assert_released(self.submit(), "UNKNOWN", code)

    def test_engine_is_asked_only_while_its_code_could_decide(self) -> None:
        with patch.object(
            self.engine, "misreports_crash", create=True, side_effect=RuntimeError
        ) as ask:
            self.engine.exit_code = 137
            self.assert_released(self.submit(), "UNKNOWN", 137)
            self.engine.exit_code = 0
            self.engine.on_start = lambda key: attempts.cancel(self.db, key)
            self.assert_released(self.submit(), "CANCELLED", 0)
            ask.assert_not_called()
            self.engine.on_start = None
            held = self.submit()
            self.assertEqual((held["phase"], held["terminal"]), ("HOLD", None))
            row = recovery.reconcile(self.db, self.engine, held["id"])
            self.assert_released(row, "UNKNOWN", 0)
            ask.assert_called_once_with()

    def test_cancellation_and_controller_timeout_still_decide_a_held_end(self) -> None:
        for timed_out, cancelled, outcome in (
            (False, True, "CANCELLED"),
            (True, False, "TIMEOUT"),
            (True, True, "CANCELLED"),
        ):
            with self.subTest(timed_out=timed_out, cancelled=cancelled):
                self.engine.timeout = timed_out
                lost = "stop" if timed_out else "inspect"
                with patch.object(self.engine, lost, side_effect=RuntimeError):
                    held = self.submit()
                self.assertEqual((held["phase"], held["outcome"]), ("HOLD", None))
                if cancelled:
                    attempts.cancel(self.db, held["id"])
                self.engine.containers[held["container_id"]].update(
                    status="exited", exit_code=0
                )
                row = recovery.reconcile(self.db, self.engine, held["id"])
                self.assert_released(row, outcome, 0)

    def test_timeout_outlives_a_controller_that_dies_during_the_stop(self) -> None:
        stop = self.engine.stop

        def sent(*args) -> None:
            stop(*args)
            raise KeyboardInterrupt

        self.engine.timeout = True
        for effect in (sent, KeyboardInterrupt):
            with self.subTest(sent=effect is sent):
                with (
                    patch.object(self.engine, "stop", side_effect=effect),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    self.submit()
                (container,) = self.engine.containers.values()
                self.assertEqual(
                    container["status"], "exited" if effect is sent else "running"
                )
                # Recovery repeats a stop that never reached the container.
                key = container["attempt_id"]
                row = recovery.reconcile(self.db, self.engine, key)
                self.assert_released(row, "TIMEOUT", 137)

    def test_timeout_counts_after_an_earlier_hold(self) -> None:
        self.engine.timeout = True
        self.engine.on_start = lambda key: recovery.mark_lost(self.db, "worker")
        self.assert_released(self.submit(), "TIMEOUT", 137)

    def test_cancellation_counts_until_the_outcome_is_stored(self) -> None:
        conclude, write = attempts.conclude, self.db.write
        rival = Database(self.db.home)

        def cancelled_at_the_lock(db, key, build) -> dict:
            def cancel_first():
                attempts.cancel(rival, key)
                return write()

            with patch.object(db, "write", side_effect=cancel_first):
                return conclude(db, key, build)

        with patch.object(attempts, "conclude", side_effect=cancelled_at_the_lock):
            self.assert_released(self.submit(), "CANCELLED", 0)

    def test_cancellation_during_a_failed_check_needs_no_second_command(self) -> None:
        """The cancelling process finds the lock taken and leaves the rest here."""
        hold = attempts.hold
        rival = Database(self.db.home)

        def cancel(*_) -> None:
            (container,) = self.engine.containers.values()
            row = recovery.cancel(rival, self.engine, container["attempt_id"])
            self.assertEqual((row["phase"], row["cancel_requested"]), ("RUNNING", 1))
            raise RuntimeError

        def cancel_before_the_hold(*args) -> None:
            attempts.cancel(rival, args[1])
            hold(*args)

        for moment in ("during the check", "after it"):
            during = moment == "during the check"
            with (
                self.subTest(moment=moment),
                patch.object(
                    self.engine,
                    "misreports_crash",
                    create=True,
                    side_effect=cancel if during else RuntimeError,
                ),
                patch.object(
                    attempts,
                    "hold",
                    side_effect=hold if during else cancel_before_the_hold,
                ),
            ):
                self.assert_released(self.submit(), "CANCELLED", 0)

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
