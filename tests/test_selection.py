"""Atomic local candidate admission and single dispatch under contention and loss."""

import io
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu import cli
from roplu.execution import attempts, recovery, runner, selection, workload
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers import registry
from roplu.workers.inventory import snapshot


class SelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = self.enterContext(TemporaryDirectory())
        self.root = Path(folder).resolve()
        self.cfg = Config(self.root / "state", cpus=1.25)
        self.db = Database(self.cfg.home)
        for slot in ("a", "b"):
            registry.register(self.db, "node", "worker-" + slot, slot)
        self.engine = FakeEngine()
        self.payload = workload.demo()

    def reserve(self, resources=("a", "b"), task="task", **kwargs) -> str:
        return selection.reserve_any(
            self.db,
            task,
            resources,
            workload.revision(self.payload),
            IMAGE,
            self.cfg.limits(),
            self.engine.daemon_id,
            **kwargs,
        )

    def submit(self, resources=("a", "b"), **kwargs) -> dict:
        return selection.submit_any(
            self.db, self.engine, self.cfg, "task", resources, self.payload, **kwargs
        )

    def counts(self) -> tuple[int, int]:
        with self.db.read() as conn:
            return (
                conn.execute("SELECT count(*) FROM attempts").fetchone()[0],
                conn.execute("SELECT count(*) FROM events").fetchone()[0],
            )

    def command(self, *extra) -> tuple[int, str, str]:
        source = self.root / "workload"
        source.mkdir(exist_ok=True)
        for name, code in json.loads(self.payload).items():
            (source / name).write_text(code)
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(cli, "_docker", return_value=self.engine),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = cli.main(
                [
                    "--home",
                    str(self.cfg.home),
                    "--json",
                    "run-any",
                    str(source),
                    "--resource",
                    "a",
                    "--resource",
                    "b",
                    "--task",
                    "task",
                    *extra,
                ]
            )
        return code, out.getvalue(), err.getvalue()

    def test_preference_order_and_occupied_slots(self) -> None:
        first = self.reserve(("b", "a"))
        self.assertEqual(attempts.fetch(self.db, first)["resource_id"], "b")
        attempts.hold(self.db, first, "retain original evidence")
        before = attempts.fetch(self.db, first)
        second = self.reserve(("b", "a"), task="second")
        self.assertEqual(attempts.fetch(self.db, second)["resource_id"], "a")
        self.assertEqual(attempts.fetch(self.db, first), before)
        with self.assertRaises(selection.NoEligibleResource):
            self.reserve(task="third")
        self.assertEqual(
            snapshot(self.db)["capacity"], dict(total=2, free=0, leased=1, held=1)
        )

    def test_every_candidate_is_validated_before_admission(self) -> None:
        for resources, error in (
            ([], ValueError),
            ("a", ValueError),
            ({"a", "b"}, ValueError),
            (("a", "a"), ValueError),
            (("a", "../b"), ValueError),
            (("a", None), ValueError),
            (("missing", "a"), KeyError),
            (("a", "missing"), KeyError),
            ([f"slot-{i}" for i in range(65)], ValueError),
        ):
            with self.subTest(resources=resources), self.assertRaises(error):
                self.reserve(resources)
            self.assertEqual(self.counts(), (0, 0))

    def test_candidate_count_upper_boundary(self) -> None:
        resources = [f"slot-{i}" for i in range(64)]
        for resource in resources:
            registry.register(self.db, "node", "worker", resource)
        key = self.reserve(resources)
        self.assertEqual(attempts.fetch(self.db, key)["resource_id"], resources[0])

    def test_skip_ineligible_workers_without_refreshing_them(self) -> None:
        changes = (
            ("draining", 1),
            ("health", "UNKNOWN"),
            ("health", "UNHEALTHY"),
            ("unhealthy_since", "2026-01-01T00:00:00Z"),
            ("backend", "other"),
            ("capabilities", "[]"),
            ("heartbeat_at", None),
            ("heartbeat_at", "invalid"),
            ("heartbeat_at", "2000-01-01T00:00:00Z"),
            ("heartbeat_at", "9999-01-01T00:00:00Z"),
        )
        candidates = []
        for index, (column, value) in enumerate(changes):
            resource = f"blocked-{index}"
            candidates.append(resource)
            registry.register(self.db, "node", resource, resource)
            with self.db.write() as conn:
                conn.execute(
                    f"UPDATE workers SET {column}=? WHERE id=?", (value, resource)
                )
        before = snapshot(self.db)["workers"]
        key = self.reserve((*candidates, "b"))
        row = attempts.fetch(self.db, key)
        self.assertEqual(row["resource_id"], "b")
        self.assertEqual(row["limits"], self.cfg.limits())
        after = snapshot(self.db)["workers"]
        self.assertEqual(
            [w for w in before if w["id"].startswith("blocked-")],
            [w for w in after if w["id"].startswith("blocked-")],
        )

    def test_heartbeat_boundary_uses_configured_window(self) -> None:
        with self.db.write() as conn:
            conn.execute("UPDATE workers SET heartbeat_at='2026-01-01T00:00:00Z'")
        with patch(
            "roplu.execution.selection.utcnow", return_value="2026-01-01T00:01:00Z"
        ):
            key = self.reserve(("a",), ttl_s=60)
            self.assertEqual(attempts.fetch(self.db, key)["resource_id"], "a")
            with self.assertRaises(selection.NoEligibleResource):
                self.reserve(("b",), task="other", ttl_s=59)

    def test_global_drain_and_invalid_policy_fail_closed(self) -> None:
        for value in ("1", "invalid"):
            with self.db.write() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO settings VALUES ('drain', ?)", (value,)
                )
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.submit()
            self.assertEqual(self.counts(), (0, 0))
            self.assertEqual(self.engine.calls, [])

    def test_duplicate_input_spelling_cannot_move_to_another_candidate(self) -> None:
        digest = workload.revision(self.payload).removeprefix("sha256:")
        key = attempts.reserve(
            self.db,
            "task",
            "a",
            digest,
            IMAGE,
            self.cfg.limits(),
            self.engine.daemon_id,
        )
        attempts.hold(self.db, key, "unconfirmed")
        self.db = Database(self.cfg.home, initialize=False)
        with self.assertRaisesRegex(ValueError, "already active"):
            self.submit(("b",))
        self.assertEqual(self.counts()[0], 1)
        self.assertEqual(self.engine.calls, [])
        self.assertIsNone(snapshot(self.db)["resources"][1]["attempt_id"])

    def test_event_failure_rolls_back_and_does_not_try_next_slot(self) -> None:
        with self.db.write() as conn:
            conn.execute("""CREATE TRIGGER fail_first_event BEFORE INSERT ON events
                WHEN (SELECT resource_id FROM attempts WHERE id=NEW.attempt_id)='a'
                BEGIN SELECT RAISE(ABORT, 'event failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.submit()
        self.assertEqual(self.counts(), (0, 0))
        self.assertEqual(self.engine.calls, [])

    def test_operation_identity_is_not_reassigned_after_reservation(self) -> None:
        key = self.reserve(operation_id="f" * 32)
        self.assertEqual(key, "f" * 32)
        with self.assertRaises(sqlite3.IntegrityError):
            self.reserve(("b",), task="other", operation_id=key)
        self.assertEqual(self.counts(), (1, 1))

    def test_concurrent_clients_fill_distinct_slots_without_overbooking(self) -> None:
        gate = Barrier(3, timeout=10)

        def compete(index: int) -> str | None:
            db = Database(self.cfg.home, initialize=False)
            gate.wait()
            try:
                return selection.reserve_any(
                    db,
                    f"task-{index}",
                    ("a", "b"),
                    workload.revision(self.payload),
                    IMAGE,
                    self.cfg.limits(),
                    self.engine.daemon_id,
                )
            except selection.NoEligibleResource:
                return None

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(compete, range(3), timeout=20))
        self.assertEqual(results.count(None), 1)
        rows = [attempts.fetch(self.db, key) for key in results if key is not None]
        self.assertEqual({row["resource_id"] for row in rows}, {"a", "b"})
        self.assertEqual(len({row["id"] for row in rows}), 2)
        self.assertEqual(self.counts(), (2, 2))

    def test_concurrent_matching_requests_reserve_only_once(self) -> None:
        gate = Barrier(2, timeout=10)

        def compete(_index: int) -> str | None:
            db = Database(self.cfg.home, initialize=False)
            gate.wait()
            try:
                return selection.reserve_any(
                    db,
                    "task",
                    ("a", "b"),
                    workload.revision(self.payload),
                    IMAGE,
                    self.cfg.limits(),
                    self.engine.daemon_id,
                )
            except ValueError as exc:
                self.assertIn("already active", str(exc))
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, range(2), timeout=20))
        self.assertEqual(results.count(None), 1)
        self.assertEqual(self.counts(), (1, 1))
        self.assertEqual(snapshot(self.db)["capacity"]["free"], 1)

    def test_unknown_dispatch_never_tries_next_candidate(self) -> None:
        def lost_reply(_key: str) -> None:
            raise OSError("lost start reply")

        self.engine.on_start = lost_reply
        held = self.submit()
        self.assertEqual((held["resource_id"], held["phase"]), ("a", "HOLD"))
        self.assertEqual(self.engine.calls, ["create", "start"])
        self.db = Database(self.cfg.home, initialize=False)
        with self.assertRaises(ValueError):
            self.submit()
        self.assertEqual(self.engine.calls, ["create", "start"])
        self.engine.containers[held["container_id"]].update(status="exited")
        result = recovery.reconcile(self.db, self.engine, held["id"])
        self.assertEqual((result["phase"], result["outcome"]), ("RELEASED", "UNKNOWN"))
        self.assertEqual(self.engine.calls.count("start"), 1)
        self.assertEqual(self.counts()[0], 1)

    def test_lost_create_reply_and_dispatch_lock_failure_retain_the_selected_slot(
        self,
    ) -> None:
        create = self.engine.create

        def lost_create(*args):
            create(*args)
            raise TimeoutError

        with patch.object(self.engine, "create", side_effect=lost_create):
            held = self.submit(("a", "b"))
        self.assertEqual((held["resource_id"], held["phase"]), ("a", "HOLD"))
        self.assertEqual(self.engine.calls, ["create"])
        with patch.object(runner, "exclusive", side_effect=BlockingIOError):
            other = selection.submit_any(
                self.db, self.engine, self.cfg, "other", ("b",), self.payload
            )
        self.assertEqual((other["resource_id"], other["phase"]), ("b", "HOLD"))
        self.assertEqual(self.engine.calls, ["create"])
        self.assertEqual(self.counts()[0], 2)

    def test_preflight_failure_reserves_nothing(self) -> None:
        with patch.object(
            self.engine, "preflight", create=True, side_effect=RuntimeError
        ):
            with self.assertRaises(RuntimeError):
                self.submit()
        self.assertEqual(self.counts(), (0, 0))
        self.assertEqual(self.engine.calls, [])

    def test_cli_runs_on_second_candidate_and_reports_the_selected_identity(
        self,
    ) -> None:
        first = self.reserve(("a",), task="already-running")
        attempts.hold(self.db, first, "unconfirmed")
        code, out, err = self.command()
        self.assertEqual((code, err), (0, ""))
        row = json.loads(out)
        self.assertEqual(
            (row["resource_id"], row["phase"], row["outcome"]),
            ("b", "RELEASED", "SUCCEEDED"),
        )
        self.assertEqual(attempts.fetch(self.db, first)["phase"], "HOLD")
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_cli_no_capacity_reports_no_admission(self) -> None:
        registry.drain(self.db, "worker-a", True)
        registry.drain(self.db, "worker-b", True)
        code, out, err = self.command()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("No eligible candidate slot", json.loads(err)["error"])
        self.assertEqual(self.counts(), (0, 0))
        self.assertEqual(self.engine.calls, [])

    def test_cli_preserves_failure_and_uncertainty_exit_statuses(self) -> None:
        self.engine.exit_code = 1
        code, out, err = self.command()
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(json.loads(out)["outcome"], "FAILED")
        self.assertEqual(self.engine.calls.count("start"), 1)
        with patch.object(self.engine, "inspect", side_effect=OSError):
            code, out, err = self.command()
        self.assertEqual((code, err), (3, ""))
        self.assertEqual(json.loads(out)["phase"], "HOLD")
        self.assertEqual(self.engine.calls.count("start"), 2)
        self.assertEqual(self.counts()[0], 2)
        self.assertIsNone(snapshot(self.db)["resources"][1]["attempt_id"])
