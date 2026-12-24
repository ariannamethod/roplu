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
                row = self.submit()
                self.assertEqual(
                    (row["phase"], row["outcome"], row["exit_code"]),
                    ("RELEASED", outcome, code),
                )

    def test_exit_code_without_the_workers_line_is_unknown_and_releases(self) -> None:
        self.engine.log = b""
        for code in (
            0,  # Written by Docker Engine 24.0.0 to 24.0.2 after a crash.
            1,
            2,  # The worker rejected its input. No test ran.
            124,
            125,  # Docker could not run the container.
            137,  # SIGKILL
            143,  # SIGTERM, for example from an engine shutdown.
            255,  # Written by an engine that recovered from a crash.
        ):
            with self.subTest(code=code):
                self.engine.exit_code = code
                row = self.submit()
                self.assertEqual(
                    (row["phase"], row["outcome"], row["exit_code"]),
                    ("RELEASED", "UNKNOWN", code),
                )
                self.assertTrue(row["cleanup"]["absent"])
                self.assertEqual(snapshot(self.db)["capacity"]["free"], 1)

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
                with exclusive(self.db.home, row["id"]):
                    closed = runner.finish(self.db, self.engine, row["id"])
                self.assertEqual(
                    (closed["phase"], closed["outcome"]), ("RELEASED", "SUCCEEDED")
                )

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
                row = self.submit()
                self.assertEqual(
                    (row["phase"], row["outcome"], row["exit_code"]),
                    ("RELEASED", outcome, code),
                )
                read_log.assert_not_called()

    def test_backend_without_a_log_cannot_prove_a_result(self) -> None:
        with patch.object(self.engine, "read_log", None):
            row = self.submit()
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "UNKNOWN"))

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
                    with exclusive(self.db.home, held["id"]):
                        row = runner.finish(self.db, self.engine, held["id"])
                    self.assertEqual(
                        (row["phase"], row["outcome"], row["exit_code"]),
                        ("RELEASED", outcome, code),
                    )
                    self.assertTrue(row["cleanup"]["absent"])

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
                with exclusive(self.db.home, held["id"]):
                    row = runner.finish(self.db, self.engine, held["id"])
                self.assertEqual(
                    (row["phase"], row["outcome"], row["exit_code"]),
                    ("RELEASED", outcome, 0),
                )

    def test_controller_timeout_replaces_an_earlier_cause_of_the_hold(self) -> None:
        self.engine.timeout = True
        self.engine.on_start = lambda key: recovery.mark_lost(self.db, "worker")
        with patch.object(self.engine, "stop", side_effect=RuntimeError):
            held = self.submit()
        attempts.hold(self.db, held["id"], "recovery unconfirmed")
        held = attempts.fetch(self.db, held["id"])
        self.assertEqual(
            (held["phase"], held["reason"]), ("HOLD", attempts.TIMEOUT_HOLD)
        )
        self.engine.containers[held["container_id"]].update(
            status="exited", exit_code=143
        )
        with exclusive(self.db.home, held["id"]):
            row = runner.finish(self.db, self.engine, held["id"])
        self.assertEqual(
            (row["phase"], row["outcome"], row["exit_code"]),
            ("RELEASED", "TIMEOUT", 143),
        )

    def test_controller_timeout_survives_a_controller_that_dies_next(self) -> None:
        start = self.engine.start

        def late_reply(*args) -> None:
            start(*args)  # The worker finishes and confirms a passing test.
            raise TimeoutError

        for lost_worker in (False, True):
            with self.subTest(lost_worker=lost_worker):
                self.engine.on_start = lambda key: (
                    recovery.mark_lost(self.db, "worker") if lost_worker else None
                )
                with (
                    patch.object(self.engine, "start", side_effect=late_reply),
                    patch.object(self.engine, "inspect", side_effect=KeyboardInterrupt),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    self.submit()
                (container,) = self.engine.containers.values()
                row = recovery.reconcile(
                    Database(self.db.home), self.engine, container["attempt_id"]
                )
                self.assertEqual(
                    (row["phase"], row["outcome"], row["exit_code"]),
                    ("RELEASED", "TIMEOUT", 0),
                )
                heartbeat(self.db, "worker")

    def test_cancellation_counts_until_the_outcome_is_stored(self) -> None:
        conclude = attempts.conclude

        def cancelled_meanwhile(db, key, build) -> dict:
            attempts.cancel(db, key)
            return conclude(db, key, build)

        read_log = self.engine.read_log

        def cancelled_while_reading(cid: str) -> bytes:
            key = self.engine.containers[cid]["attempt_id"]
            recovery.cancel(self.db, self.engine, key)
            return read_log(cid)

        def cancelled_without_an_answer(cid: str) -> bytes:
            cancelled_while_reading(cid)
            raise TimeoutError

        for owner, name, effect in (
            (attempts, "conclude", cancelled_meanwhile),
            (self.engine, "read_log", cancelled_while_reading),
            (self.engine, "read_log", cancelled_without_an_answer),
        ):
            with (
                self.subTest(effect.__name__),
                patch.object(owner, name, side_effect=effect),
            ):
                row = self.submit()
                self.assertEqual(
                    (row["phase"], row["outcome"], row["exit_code"]),
                    ("RELEASED", "CANCELLED", 0),
                )

        def cancelled_on_another_engine(cid: str) -> bytes:
            cancelled_while_reading(cid)
            self.engine.daemon_id = "replacement"
            raise RuntimeError

        self.engine.calls.clear()
        with patch.object(
            self.engine, "read_log", side_effect=cancelled_on_another_engine
        ):
            held = self.submit()
        self.assert_held(held)
        self.assertIsNone(held["terminal"])
        self.assertNotIn("remove", self.engine.calls)

    def test_recovery_sends_the_stop_that_the_controller_did_not(self) -> None:
        self.engine.timeout = True
        for failure in (RuntimeError, KeyboardInterrupt):
            with self.subTest(failure=failure.__name__):
                with (
                    patch.object(self.engine, "stop", side_effect=failure),
                    suppress(KeyboardInterrupt),
                ):
                    self.submit()
                (container,) = self.engine.containers.values()
                self.assertEqual(container["status"], "running")
                row = recovery.reconcile(
                    Database(self.db.home), self.engine, container["attempt_id"]
                )
                self.assertEqual(
                    (row["phase"], row["outcome"], row["exit_code"]),
                    ("RELEASED", "TIMEOUT", 137),
                )

    def test_no_other_code_decides_an_outcome(self) -> None:
        attempt = {"cancel_requested": 0, "reason": None}
        decided = {
            code: outcome
            for code in range(256)
            if (outcome := runner._outcome(attempt, code, True)) != "UNKNOWN"
        }
        self.assertEqual(
            decided, {0: "SUCCEEDED", 1: "FAILED", 2: "FAILED", 124: "TIMEOUT"}
        )
        self.assertEqual(
            {runner._outcome(attempt, code, False) for code in range(256)}, {"UNKNOWN"}
        )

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
