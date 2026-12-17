"""Non-execution proofs using real SQLite state, synthetic observations and no daemon."""

import json
import sqlite3
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.evidence import artifacts, records
from roplu.execution import attempts
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.state.locking import exclusive
from roplu.workers.registry import register
from roplu.execution.withdrawal import _release_created, _stage_created, withdraw


class WithdrawalTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name).resolve() / "state")
        register(self.db, "node", "worker", "slot")
        self.key = self.reserve()

    def reserve(self) -> str:
        return attempts.reserve(
            self.db,
            "task",
            "slot",
            "a" * 40,
            IMAGE,
            Config(self.db.home).limits(),
            "local",
        )

    def record(self) -> dict:
        record = records.attempt_record(self.db, self.key)
        self.assertTrue(records.verify_record(record))
        return record

    def bind(self) -> dict:
        attempts.starting(self.db, self.key)
        attempts.bind(self.db, self.key, "b" * 64)
        return attempts.fetch(self.db, self.key)

    def test_no_dispatch_receipt_and_late_replay_after_reuse(self) -> None:
        row = withdraw(self.db, self.key)
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "CANCELLED"))
        for field in ("container_id", "exit_code", "cleanup"):
            self.assertIsNone(row[field])
        self.assertEqual(row["terminal"]["non_execution"], "NOT_DISPATCHED")
        body = json.loads(artifacts.read_bytes(self.db, self.key))
        self.assertNotIn("exit_code", body)
        self.assertEqual(body["attempt_id"], self.key)
        self.assertEqual(body["non_execution"], "NOT_DISPATCHED")
        record = self.record()
        self.assertEqual(
            [e["kind"] for e in record["events"]],
            ["RESERVED", "CANCEL_REQUESTED", "WITHDRAWN", "RELEASED"],
        )
        other = self.reserve()
        self.assertEqual(withdraw(self.db, self.key), row)
        with self.assertRaises(ValueError):
            attempts.starting(self.db, self.key)
        self.assertEqual(self.record(), record)
        self.assertEqual(attempts.fetch(self.db, other)["phase"], "RESERVED")

    def test_owner_and_held_reservation(self) -> None:
        before = self.record()
        with exclusive(self.db.home, self.key), self.assertRaises(BlockingIOError):
            withdraw(self.db, self.key)
        self.assertEqual(self.record(), before)
        attempts.cancel(self.db, self.key)
        attempts.hold(self.db, self.key, "worker lost")
        result = withdraw(Database(self.db.home), self.key)
        self.assertEqual(result["reason"], "worker lost")
        kinds = [e["kind"] for e in self.record()["events"]]
        self.assertEqual(kinds.count("CANCEL_REQUESTED"), 1)
        self.assertEqual(kinds[-2:], ["WITHDRAWN", "RELEASED"])

    def test_release_failure_rolls_back_cancel_receipt_and_artifact(self) -> None:
        before = self.record()
        with self.db.write() as conn:
            conn.execute("""CREATE TRIGGER interrupt BEFORE INSERT ON events
                WHEN NEW.kind='RELEASED'
                BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            withdraw(self.db, self.key)
        self.db = Database(self.db.home)
        self.assertEqual(self.record(), before)
        with self.assertRaises(ValueError):
            self.reserve()

    def test_started_but_unbound_is_not_proof_of_non_execution(self) -> None:
        attempts.starting(self.db, self.key)
        attempts.hold(self.db, self.key, "lost create response")
        before = self.record()
        with self.assertRaises(ValueError):
            withdraw(self.db, self.key)
        self.assertEqual(self.record(), before)

    def test_created_receipt_survives_interrupted_cleanup(self) -> None:
        row = self.bind()
        with exclusive(self.db.home, self.key):
            staged = _stage_created(self.db, row)
            self.assertEqual(staged["phase"], "VERIFYING")
            self.assertEqual(staged["terminal"]["non_execution"], "NEVER_STARTED")
            self.assertIsNone(staged["exit_code"])
            self.assertIsNone(staged["cleanup"])
            self.record()
            attempts.hold(self.db, self.key, "cleanup uncertain")
        self.db = Database(self.db.home)
        with self.assertRaises(ValueError):
            self.reserve()
        held = attempts.fetch(self.db, self.key)
        with exclusive(self.db.home, self.key):
            self.assertEqual(_stage_created(self.db, held), held)
            cleanup = attempts._identity(held) | {"absent": True}
            released = _release_created(self.db, held, cleanup)
            self.assertEqual(released["phase"], "RELEASED")
            self.assertEqual(released["cleanup"], cleanup)
            self.assertEqual(released["artifact_digest"], staged["artifact_digest"])
            self.assertEqual(_release_created(self.db, released, cleanup), released)
        self.assertEqual(
            [e["kind"] for e in self.record()["events"]].count("WITHDRAWN"), 1
        )

    def test_recovered_binding_and_exact_cleanup_only(self) -> None:
        attempts.starting(self.db, self.key)
        attempts.hold(self.db, self.key, "lost create response")
        attempts.bind(self.db, self.key, "c" * 64)
        row = attempts.fetch(self.db, self.key)
        with exclusive(self.db.home, self.key):
            cleanup = attempts._identity(row) | {"absent": True}
            with self.assertRaises(ValueError):
                _release_created(self.db, row, cleanup)
            staged = _stage_created(self.db, row)
            before = self.record()
            for change in (
                {"absent": 1},
                {"absent": False},
                {"attempt_id": "f" * 32},
                {"daemon_id": "other"},
                {"container_id": "d" * 64},
                {"extra": True},
            ):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    _release_created(self.db, staged, cleanup | change)
            with self.assertRaises(ValueError):
                attempts.release(self.db, self.key, cleanup)
            self.assertEqual(self.record(), before)
            _release_created(self.db, staged, cleanup)
        self.record()

    def test_running_before_hold_or_stale_observation_blocks_staging(self) -> None:
        row = self.bind()
        attempts.running(self.db, self.key)
        attempts.hold(self.db, self.key, "disconnected")
        held = attempts.fetch(self.db, self.key)
        before = self.record()
        with exclusive(self.db.home, self.key):
            for snapshot in (row, held):
                with self.assertRaises(ValueError):
                    _stage_created(self.db, snapshot)
        self.assertEqual(self.record(), before)

    def test_recheck_stored_artifact_and_binding_before_cleanup(self) -> None:
        row = self.bind()
        with exclusive(self.db.home, self.key):
            staged = _stage_created(self.db, row)
            cleanup = attempts._identity(row) | {"absent": True}
            with self.db.write() as conn:
                conn.execute("UPDATE artifacts SET body = ?", (b"{}",))
            with self.assertRaises(ValueError):
                _stage_created(self.db, staged)
            with self.assertRaises(ValueError):
                _release_created(self.db, staged, cleanup)
        self.assertEqual(attempts.fetch(self.db, self.key), staged)

    def test_durable_history_and_raw_receipts_are_required(self) -> None:
        corruptions = (
            "UPDATE attempts SET terminal='null' WHERE id=?",
            "UPDATE attempts SET cleanup='null' WHERE id=?",
            "DELETE FROM events WHERE kind='RESERVED' AND attempt_id=?",
            """UPDATE events SET detail='{"cancel_requested":true,"from":"RESERVED"}'
               WHERE kind='CANCEL_REQUESTED' AND attempt_id=?""",
            """UPDATE events SET detail='{"from":"STARTING","cancel_requested":1,"from":"RESERVED"}'
               WHERE kind='CANCEL_REQUESTED' AND attempt_id=?""",
        )
        for index, statement in enumerate(corruptions):
            with self.subTest(statement=statement):
                slot = f"fixture-{index}"
                register(self.db, "node", "worker", slot)
                key = attempts.reserve(
                    self.db,
                    slot,
                    slot,
                    "a" * 40,
                    IMAGE,
                    Config(self.db.home).limits(),
                    "local",
                )
                attempts.cancel(self.db, key)
                with self.db.write() as conn:
                    conn.execute(statement, (key,))
                with self.assertRaises(ValueError):
                    withdraw(self.db, key)
                self.assertEqual(attempts.fetch(self.db, key)["phase"], "RESERVED")

    def test_rehashed_metadata_cannot_rebind_non_execution(self) -> None:
        withdraw(self.db, self.key)
        original = self.record()
        for section, field, value in (
            ("attempt", "resource_id", "other"),
            ("attempt", "worker_id", "other"),
            ("attempt", "input_revision", "b" * 40),
            ("attempt", "exit_code", 0),
            ("artifact", "size", original["artifact"]["size"] + 1),
        ):
            with self.subTest(section=section, field=field):
                record = deepcopy(original)
                record[section][field] = value
                record.pop("record_digest")
                record["record_digest"] = records._digest(record)
                self.assertFalse(records.verify_record(record))
