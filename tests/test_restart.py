"""Exercise restart selection independently of single-attempt recovery."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from fake_engine import FakeEngine
from roplu.execution import attempts, restart
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.registry import register


class RestartTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name).resolve() / "state")
        self.engine = FakeEngine()
        self.reconcile = Mock()
        recovery = Mock(reconcile=self.reconcile)
        self.enterContext(
            patch.dict("sys.modules", {"roplu.execution.recovery": recovery})
        )

    def reserve(self, slot: str, daemon: str = "test-daemon") -> str:
        register(self.db, "node", "worker", slot)
        return attempts.reserve(
            self.db,
            f"task-{slot}",
            slot,
            "a" * 64,
            IMAGE,
            Config(self.db.home).limits(),
            daemon,
        )

    def test_plan_is_read_only_and_omits_released(self) -> None:
        reserved = self.reserve("reserved")
        held = self.reserve("held")
        attempts.hold(self.db, held, "private detail")
        key = self.reserve("active")
        attempts.starting(self.db, key)
        before = attempts.fetch(self.db, key)
        with patch.object(self.db, "write", side_effect=AssertionError):
            rows = {row["attempt_id"]: row for row in restart.plan(self.db)}
        self.assertEqual(set(rows), {reserved, held, key})
        self.assertEqual(rows[held]["action"], "review")
        self.assertEqual(rows[reserved]["action"], "review")
        self.assertEqual(rows[key]["action"], "reconcile")
        self.assertNotIn("private detail", str(rows))
        self.assertEqual(attempts.fetch(self.db, key), before)
        attempts.bind(self.db, key, "b" * 64)
        attempts.running(self.db, key)
        identity = dict(
            attempt_id=key, daemon_id=self.engine.daemon_id, container_id="b" * 64
        )
        attempts.stage(
            self.db, key, dict(identity, exit_code=0, outcome="SUCCEEDED"), b"ok"
        )
        self.assertIn("cleanup", restart.plan(self.db)[-1]["reason"])
        attempts.release(self.db, key, dict(identity, absent=True))
        self.assertNotIn(key, [row["attempt_id"] for row in restart.plan(self.db)])
        self.reconcile.assert_not_called()

    def test_one_bounded_pass_filters_before_limiting(self) -> None:
        self.reserve("reserved")
        attempts.starting(self.db, self.reserve("foreign", "other-daemon"))
        keys = [self.reserve(f"slot-{i}") for i in range(3)]
        for key in keys:
            attempts.starting(self.db, key)
        attempts.hold(self.db, keys[0], "uncertain")
        self.reconcile.side_effect = lambda db, backend, key: attempts.fetch(db, key)
        result = restart.reconcile_pending(self.db, self.engine, 2)
        self.assertEqual([row["id"] for row in result], keys[:2])
        self.assertEqual(
            self.reconcile.call_args_list,
            [call(self.db, self.engine, k) for k in keys[:2]],
        )
        self.assertEqual(self.engine.calls, [])

    def test_later_creation_time_precedes_lexical_id_order(self) -> None:
        times = ["2026-01-01T00:00:00+00:00", "2026-01-01T00:00:01+00:00"]
        with (
            patch("roplu.workers.registry.utcnow", return_value=times[0]),
            patch("roplu.execution.reservations.utcnow", side_effect=times),
            patch("roplu.execution.reservations.uuid4") as uuid4,
        ):
            uuid4.return_value.hex = "f" * 32
            first = self.reserve("older")
            uuid4.return_value.hex = "0" * 32
            later = self.reserve("newer")
        for key in [first, later]:
            attempts.starting(self.db, key)
        restart.reconcile_pending(self.db, self.engine, after_id=first)
        self.reconcile.assert_called_once_with(self.db, self.engine, later)

    def test_cursor_must_identify_a_dispatch_on_this_daemon(self) -> None:
        foreign = self.reserve("foreign", "other-daemon")
        attempts.starting(self.db, foreign)
        local = self.reserve("local")
        attempts.starting(self.db, local)
        for cursor in [foreign, self.reserve("reserved"), "0" * 32, "", 1]:
            with self.subTest(cursor=cursor), self.assertRaises(ValueError):
                restart.reconcile_pending(self.db, self.engine, after_id=cursor)
        self.reconcile.assert_not_called()
        self.assertEqual(self.engine.calls, [])

    def test_new_attempts_wait_for_another_explicit_pass(self) -> None:
        key = self.reserve("one")
        attempts.starting(self.db, key)

        def observe(db: Database, backend: FakeEngine, attempt_id: str) -> dict:
            attempts.starting(db, self.reserve("two"))
            return attempts.fetch(db, attempt_id)

        self.reconcile.side_effect = observe
        restart.reconcile_pending(self.db, self.engine)
        self.reconcile.assert_called_once_with(self.db, self.engine, key)
        self.assertEqual(len(restart.plan(self.db)), 2)

    def test_invalid_limit_cannot_disable_bound(self) -> None:
        for limit in (0, -1, True, 1.5, 101):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                restart.reconcile_pending(self.db, self.engine, limit)
        self.reconcile.assert_not_called()

    def test_uncertain_result_is_not_retried(self) -> None:
        key = self.reserve("one")
        attempts.starting(self.db, key)
        self.reconcile.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            restart.reconcile_pending(self.db, self.engine)
        self.reconcile.assert_called_once_with(self.db, self.engine, key)
        self.assertEqual(attempts.fetch(self.db, key)["phase"], "STARTING")
        self.assertEqual(self.engine.calls, [])
