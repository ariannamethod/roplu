"""Offline withdrawal boundaries across SQLite, exports and maintenance."""

import json
import sqlite3
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.evidence import artifacts, records
from roplu.execution import attempts, restart
from roplu.integrations import bernstein
from roplu.state import maintenance
from roplu.api import views
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.integrations.exporters import JsonLinesExporter
from roplu.integrations.extensions import export_record
from roplu.state.locking import exclusive
from roplu.workers.registry import register
from roplu.execution.withdrawal import withdraw


class WithdrawalReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = Database(self.root / "state")
        register(self.db, "node", "worker", "slot")
        self.key = self.reserve()

    def reserve(self) -> str:
        return attempts.reserve(
            self.db,
            "task",
            "slot",
            "sha256:" + "a" * 64,
            IMAGE,
            Config(self.db.home).limits(),
            "daemon-π",
        )

    def state(self) -> list[str]:
        """Capture raw rows, including JSON nulls and unreferenced artifacts."""
        with self.db.read() as conn:
            return list(conn.iterdump())

    def assert_refused(self, error: type[Exception] = ValueError) -> None:
        before = self.state()
        with self.assertRaises(error):
            withdraw(self.db, self.key)
        self.assertEqual(self.state(), before)

    def test_reserved_withdrawal_has_no_invented_engine_observation(self) -> None:
        row = withdraw(self.db, self.key)
        self.assertEqual(row, attempts.fetch(self.db, self.key))
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "CANCELLED"))
        self.assertEqual(row["cancel_requested"], 1)
        for field in ("container_id", "exit_code", "cleanup"):
            self.assertIsNone(row[field])
        self.assertEqual(
            row["terminal"],
            {
                "attempt_id": self.key,
                "daemon_id": "daemon-π",
                "container_id": None,
                "outcome": "CANCELLED",
                "non_execution": "NOT_DISPATCHED",
            },
        )
        record = records.attempt_record(self.db, self.key)
        self.assertTrue(records.verify_record(record))
        self.assertIs(record["release"]["released"], True)
        self.assertEqual(
            [e["kind"] for e in record["events"]],
            ["RESERVED", "CANCEL_REQUESTED", "WITHDRAWN", "RELEASED"],
        )
        body = artifacts.read_bytes(self.db, self.key)
        digest = "sha256:" + sha256(body).hexdigest()
        self.assertEqual(row["artifact_digest"], digest)
        self.assertEqual(
            record["artifact"], {"digest": digest, "size": len(body), "verified": True}
        )
        receipt = json.loads(body)
        self.assertEqual(receipt["attempt_id"], self.key)
        for field in ("task_id", "input_revision", "outcome"):
            self.assertEqual(receipt[field], row[field])
        self.assertIsNone(receipt.get("container_id"))
        self.assertIsNone(receipt.get("exit_code"))
        self.assertEqual(json.loads(export_record(record, JsonLinesExporter())), record)
        task = {"id": "task", "status": "in_progress"}
        self.assertEqual(bernstein.report(task, record)["decision"], "failed")

    def test_cancelled_hold_replay_preserves_history_and_successor(self) -> None:
        attempts.cancel(self.db, self.key)
        attempts.hold(self.db, self.key, "dispatch lock unavailable")
        history = records.attempt_record(self.db, self.key)["events"]
        row = withdraw(self.db, self.key)
        record = records.attempt_record(self.db, self.key)
        self.assertEqual(record["events"][:-2], history)
        self.assertTrue(records.verify_record(record))
        self.assertEqual(restart.plan(self.db), [])
        self.db = Database(self.db.home)
        successor = self.reserve()
        attempts.starting(self.db, successor)
        before = self.state()
        self.assertEqual(withdraw(self.db, self.key), row)
        with self.assertRaises(ValueError):
            attempts.starting(self.db, self.key)
        self.assertEqual(self.state(), before)
        self.assertEqual(
            views.overview(self.db)["resources"][0]["attempt_id"], successor
        )

    def test_drained_backup_requires_resolution_and_restores_evidence(self) -> None:
        attempts.hold(self.db, self.key, "worker lost")
        maintenance.set_drain(self.db, True)
        path = self.root / "backup"
        with self.assertRaises(ValueError):
            maintenance.backup(self.db, path)
        withdraw(self.db, self.key)
        digest = maintenance.backup(self.db, path)
        restored = maintenance.restore(path, digest, self.root / "restored")
        view = views.overview(restored)
        self.assertTrue(view["drain"])
        self.assertEqual(view["capacity"]["free"], 1)
        self.assertEqual(view["counts"]["eligible"], 0)
        self.assertEqual(view["counts"]["active"], 0)
        self.assertTrue(
            records.verify_record(records.attempt_record(restored, self.key))
        )
        self.assertEqual(
            artifacts.read_bytes(restored, self.key),
            artifacts.read_bytes(self.db, self.key),
        )

    def test_lock_owner_and_unknown_attempt_are_untouched(self) -> None:
        with exclusive(self.db.home, self.key):
            self.assert_refused(BlockingIOError)
        before = self.state()
        with self.assertRaises(KeyError):
            withdraw(self.db, "0" * 32)
        self.assertEqual(self.state(), before)

    def test_starting_or_lost_create_response_never_permits_local_withdrawal(
        self,
    ) -> None:
        attempts.starting(self.db, self.key)
        self.assert_refused()
        attempts.hold(self.db, self.key, "dispatch unconfirmed")
        attempts.cancel(self.db, self.key)
        self.assert_refused()
        attempts.bind(self.db, self.key, "b" * 64)
        self.assert_refused()
        with self.assertRaises(ValueError):
            self.reserve()

    def test_deleted_dispatch_event_still_leaves_inconsistent_history(self) -> None:
        attempts.starting(self.db, self.key)
        attempts.hold(self.db, self.key, "dispatch unconfirmed")
        with self.db.write() as conn:
            conn.execute("DELETE FROM events WHERE kind='STARTING'")
        self.assert_refused()

    def test_missing_or_corrupt_reservation_and_ill_typed_cancel(self) -> None:
        attempts.cancel(self.db, self.key)
        with self.db.write() as conn:
            conn.execute(
                """UPDATE events SET detail='{"from":"RESERVED","cancel_requested":true}'
                   WHERE kind='CANCEL_REQUESTED'"""
            )
        self.assert_refused()
        with self.db.write() as conn:
            conn.execute(
                """UPDATE events SET detail='{"from":"RESERVED","cancel_requested":1}'
                   WHERE kind='CANCEL_REQUESTED'"""
            )
            conn.execute("UPDATE events SET detail='[]' WHERE kind='RESERVED'")
        self.assert_refused()
        with self.db.write() as conn:
            conn.execute("DELETE FROM events WHERE kind='RESERVED'")
        self.assert_refused()

    def test_inconsistent_identity_or_preexisting_evidence_is_never_overwritten(
        self,
    ) -> None:
        for field, bad in (
            ("daemon_id", " "),
            ("input_revision", "short"),
            ("image", "other"),
            ("container_id", "c" * 64),
            ("exit_code", 0),
            ("outcome", "CANCELLED"),
            ("cleanup", "null"),
            ("terminal", "null"),
            ("artifact_digest", "sha256:" + "1" * 64),
        ):
            with self.subTest(field=field):
                with self.db.write() as conn:
                    original = conn.execute(f"SELECT {field} FROM attempts").fetchone()[
                        0
                    ]
                    conn.execute(f"UPDATE attempts SET {field}=?", (bad,))
                self.assert_refused()
                with self.db.write() as conn:
                    conn.execute(f"UPDATE attempts SET {field}=?", (original,))
        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO artifacts VALUES (?, 'orphan', ?)", (self.key, b"prior")
            )
        self.assert_refused()

    def test_release_event_failure_rolls_back_every_change(self) -> None:
        with self.db.write() as conn:
            conn.execute("""CREATE TRIGGER reject_release BEFORE INSERT ON events
                WHEN NEW.kind='RELEASED'
                BEGIN SELECT RAISE(ABORT, 'interrupted release'); END""")
        self.assert_refused(sqlite3.IntegrityError)
        self.db = Database(self.db.home)
        with self.assertRaises(ValueError):
            self.reserve()

    def test_replay_revalidates_artifact_and_history(self) -> None:
        withdraw(self.db, self.key)
        body = artifacts.read_bytes(self.db, self.key)
        with self.db.write() as conn:
            conn.execute("UPDATE artifacts SET body=?", (b"substitution",))
        self.assert_refused()
        with self.db.write() as conn:
            conn.execute("UPDATE artifacts SET body=?", (body,))
            conn.execute("DELETE FROM events WHERE kind='WITHDRAWN'")
        self.assert_refused()

    def test_rehashed_inconsistent_withdrawal_cannot_be_exported(self) -> None:
        withdraw(self.db, self.key)
        original = records.attempt_record(self.db, self.key)
        for section, field, value in (
            ("attempt", "task_id", "other"),
            ("attempt", "daemon_id", "other"),
            ("attempt", "input_revision", "b" * 64),
            ("attempt", "exit_code", 0),
            ("attempt", "container_id", "c" * 64),
            ("attempt", "cleanup", {"absent": True}),
            ("artifact", "size", original["artifact"]["size"] + 1),
            ("artifact", "verified", False),
        ):
            with self.subTest(section=section, field=field):
                record = deepcopy(original)
                record[section][field] = value
                del record["record_digest"]
                record["record_digest"] = (
                    "sha256:" + sha256(records.canonical(record)).hexdigest()
                )
                self.assertFalse(records.verify_record(record))
                with self.assertRaises(ValueError):
                    export_record(record, JsonLinesExporter())
