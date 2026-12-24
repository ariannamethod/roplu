"""Run the local lifecycle against real state and deterministic observations."""

import json
import unittest
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine, worker_line
from roplu.execution import attempts, recovery, runner
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.inventory import snapshot
from roplu.state.locking import exclusive
from roplu.workers.registry import heartbeat, register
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
        self.assertEqual(
            self.engine.calls,
            ["create", "start", "inspect", "read_log", "remove", "inspect"],
        )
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

    def test_exit_code_with_the_workers_line_decides_the_outcome(self) -> None:
        for code, outcome in (
            (0, "SUCCEEDED"),
            (1, "FAILED"),
            (2, "FAILED"),  # The test run was killed before it could exit.
            (124, "TIMEOUT"),
        ):
            with self.subTest(code=code):
                self.engine.exit_code = code
                self.assert_released(self.submit(), outcome, code)

    def test_exit_code_without_the_workers_line_is_unknown_and_releases(self) -> None:
        self.engine.log = b""
        for code in (
            0,  # Written by Docker Engine 24.0.0 to 24.0.2 after a crash.
            1,
            2,  # The worker has no result, for example a rejected input.
            124,
            125,  # Docker could not run the container.
            137,  # SIGKILL
            143,  # SIGTERM, for example from an engine shutdown.
            255,  # Written by an engine that recovered from a crash.
        ):
            with self.subTest(code=code):
                self.engine.exit_code = code
                self.assert_released(self.submit(), "UNKNOWN", code)

    def test_no_other_code_decides_an_outcome(self) -> None:
        attempt = {"cancel_requested": 0, "reason": None}

        def outcomes(confirmed: bool) -> dict[int, str]:
            found = {
                code: runner._outcome(attempt, False, code, confirmed)
                for code in range(256)
            }
            return {code: name for code, name in found.items() if name != "UNKNOWN"}

        self.assertEqual(
            outcomes(True), {0: "SUCCEEDED", 1: "FAILED", 2: "FAILED", 124: "TIMEOUT"}
        )
        self.assertEqual(outcomes(False), {})

    def test_only_the_exact_line_for_this_attempt_input_and_exit_counts(self) -> None:
        start = self.engine.start
        for name, outcome, log in (
            ("noise around", "SUCCEEDED", lambda line, key: b"\xff\n" + line + b"b"),
            ("joined to noise", "UNKNOWN", lambda line, key: b"a" + line),
            ("spaces around", "UNKNOWN", lambda line, key: b" " + line[:-1] + b" \n"),
            ("truncated", "UNKNOWN", lambda line, key: line[:-2] + b"\n"),
            ("not terminated", "UNKNOWN", lambda line, key: line[:-1]),
            ("other attempt", "UNKNOWN", lambda *_: worker_line("f" * 32, demo(), 0)),
            ("other exit", "UNKNOWN", lambda _, key: worker_line(key, demo(), 1)),
            ("other input", "UNKNOWN", lambda _, key: worker_line(key, b"part", 0)),
            ("repeated", "SUCCEEDED", lambda line, key: line + line),
            ("two results", "UNKNOWN", lambda line, key: line[:-3] + b"124}\n" + line),
            ("reversed", "UNKNOWN", lambda line, key: line + line[:-3] + b"124}\n"),
            (
                "two inputs",
                "SUCCEEDED",
                lambda line, key: worker_line(key, b"", 1) + line,
            ),
        ):

            def replace_log(cid: str, payload: bytes, timeout_s: int) -> None:
                start(cid, payload, timeout_s)
                key = self.engine.containers[cid]["attempt_id"]
                self.engine.logs[cid] = log(worker_line(key, payload, 0), key)

            with (
                self.subTest(name),
                patch.object(self.engine, "start", side_effect=replace_log),
            ):
                self.assertEqual(self.submit()["outcome"], outcome)

    def test_unusable_log_answer_holds_until_the_line_can_be_read(self) -> None:
        def other_engine(cid: str) -> bytes:
            self.engine.daemon_id = "replacement"
            return b""

        for answer in (
            {"side_effect": TimeoutError},
            {"side_effect": RuntimeError},
            {"side_effect": other_engine},
            {"return_value": None},
            {"return_value": "text"},
        ):
            with self.subTest(answer=answer):
                self.engine.calls.clear()
                with patch.object(self.engine, "read_log", **answer):
                    row = self.submit()
                self.engine.daemon_id = "test-daemon"
                self.assert_held(row)
                self.assertIsNone(row["terminal"])
                self.assertNotIn("remove", self.engine.calls)
                closed = recovery.reconcile(self.db, self.engine, row["id"])
                self.assert_released(closed, "SUCCEEDED", 0)

    def test_log_is_not_needed_where_no_line_can_change_the_outcome(self) -> None:
        start = self.engine.start

        def cancelled(*args) -> None:
            start(*args)
            attempts.cancel(self.db, self.engine.containers[args[0]]["attempt_id"])

        def late(*args) -> None:
            start(*args)
            raise TimeoutError

        for code, effect, outcome in (
            (125, start, "UNKNOWN"),
            (137, start, "UNKNOWN"),
            (255, start, "UNKNOWN"),
            (0, cancelled, "CANCELLED"),
            (0, late, "TIMEOUT"),
        ):
            with (
                self.subTest(code=code, outcome=outcome),
                patch.object(self.engine, "start", side_effect=effect),
                patch.object(self.engine, "read_log") as read_log,
            ):
                self.engine.exit_code = code
                self.assert_released(self.submit(), outcome, code)
                read_log.assert_not_called()

    def test_backend_without_a_log_cannot_prove_a_result(self) -> None:
        with patch.object(self.engine, "read_log", None):
            self.assert_released(self.submit(), "UNKNOWN", 0)

    def test_only_the_line_settles_an_end_that_nobody_watched(self) -> None:
        start = self.engine.start

        def lose_reply(*args) -> None:
            start(*args)
            raise RuntimeError("connection lost")

        losses = (
            ("start", lose_reply, "dispatch unconfirmed"),
            ("inspect", RuntimeError, "terminal or cleanup unconfirmed"),
        )
        for code, log, outcome in (
            (0, None, "SUCCEEDED"),
            (1, None, "FAILED"),
            (2, None, "FAILED"),
            (124, None, "TIMEOUT"),
            (255, None, "UNKNOWN"),
            # An engine that lost a container in a crash can later report 0 for it.
            (0, b"", "UNKNOWN"),
            (1, b"", "UNKNOWN"),
            (124, b"", "UNKNOWN"),
        ):
            for lost, effect, reason in losses:
                with self.subTest(code=code, log=log, lost=lost):
                    self.engine.exit_code, self.engine.log = code, log
                    with patch.object(self.engine, lost, side_effect=effect):
                        held = self.submit()
                    self.assertEqual((held["phase"], held["reason"]), ("HOLD", reason))
                    row = recovery.reconcile(self.db, self.engine, held["id"])
                    self.assert_released(row, outcome, code)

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

    def test_only_a_stored_timeout_outranks_the_line_of_a_passing_test(self) -> None:
        start = self.engine.start

        def late_reply(*args) -> None:
            start(*args)  # The worker finishes and confirms a passing test.
            raise TimeoutError

        # A hold keeps its first cause, so a later timeout is not on record. The
        # controller is then lost, or it survives but cannot confirm the stop.
        for held_before, failure, outcome in (
            (False, KeyboardInterrupt, "TIMEOUT"),
            (False, RuntimeError, "TIMEOUT"),
            (True, KeyboardInterrupt, "SUCCEEDED"),
            (True, RuntimeError, "SUCCEEDED"),
        ):
            with self.subTest(held_before=held_before, failure=failure):
                self.engine.on_start = lambda key: (
                    recovery.mark_lost(self.db, "worker") if held_before else None
                )
                with (
                    patch.object(self.engine, "start", side_effect=late_reply),
                    patch.object(self.engine, "inspect", side_effect=failure),
                    suppress(KeyboardInterrupt),
                ):
                    self.submit()
                (container,) = self.engine.containers.values()
                row = recovery.reconcile(
                    Database(self.db.home), self.engine, container["attempt_id"]
                )
                self.assert_released(row, outcome, 0)
                heartbeat(self.db, "worker")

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

    def test_cancellation_while_the_log_is_read_needs_no_second_command(self) -> None:
        """The cancelling process finds the lock taken and leaves the rest here."""
        read_log = self.engine.read_log
        rival = Database(self.db.home)

        def cancel(cid: str) -> bytes:
            key = self.engine.containers[cid]["attempt_id"]
            row = recovery.cancel(rival, self.engine, key)
            self.assertEqual((row["phase"], row["cancel_requested"]), ("RUNNING", 1))
            return read_log(cid)

        def cancel_and_fail(cid: str) -> bytes:
            cancel(cid)
            raise TimeoutError

        for moment, read in (
            ("during the read", cancel),
            ("during a failed read", cancel_and_fail),
        ):
            with (
                self.subTest(moment=moment),
                patch.object(self.engine, "read_log", side_effect=read),
            ):
                self.assert_released(self.submit(), "CANCELLED", 0)

    def test_cancellation_during_a_failed_start_needs_no_second_command(self) -> None:
        rival = Database(self.db.home)

        def cancel(key: str) -> None:
            row = recovery.cancel(rival, self.engine, key)
            self.assertEqual((row["phase"], row["cancel_requested"]), ("RUNNING", 1))
            raise OSError("disconnected")

        self.engine.on_start = cancel
        self.assert_released(self.submit(), "CANCELLED", 137)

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
