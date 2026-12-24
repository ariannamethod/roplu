"""Exercise exported evidence through a real SQLite database and synthetic engine."""

import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu.execution import attempts, recovery, runner
from roplu.state.config import Config
from roplu.state.db import Database
from roplu.evidence.records import attempt_record, canonical, read_record, verify_record
from roplu.workers.registry import register
from roplu.execution.workload import demo


class RecordTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = Config(Path(folder.name).resolve() / "state")
        self.db = Database(self.cfg.home)
        register(self.db, "node", "worker", "slot")
        self.engine = FakeEngine()

    def submit(self) -> dict:
        row = runner.submit(self.db, self.engine, self.cfg, "task", "slot", demo())
        return attempt_record(self.db, row["id"])

    def test_success_round_trip(self) -> None:
        record = self.submit()
        self.assertEqual(record["schema"], "roplu.execution.v1")
        attempt = record["attempt"]
        self.assertEqual(attempt["worker_id"], "worker")
        self.assertEqual(attempt["node_id"], "node")
        self.assertEqual(attempt["outcome"], "SUCCEEDED")
        self.assertIs(record["release"]["released"], True)
        self.assertIs(record["artifact"]["verified"], True)
        self.assertEqual(record["artifact"]["digest"], attempt["artifact_digest"])
        events = record["events"]
        self.assertEqual(
            [e["kind"] for e in events],
            ["RESERVED", "STARTING", "BOUND", "RUNNING", "VERIFYING", "RELEASED"],
        )
        seq = [e["seq"] for e in events]
        self.assertEqual(seq, sorted(set(seq)))
        with self.db.read() as conn:
            self.assertEqual(read_record(conn, attempt["id"]), record)
        self.assertTrue(verify_record(json.loads(json.dumps(record))))
        digest = record.pop("record_digest")
        self.assertEqual(digest, "sha256:" + sha256(canonical(record)).hexdigest())

    def test_missing_observation_is_a_valid_hold(self) -> None:
        with patch.object(
            self.engine, "inspect", side_effect=RuntimeError("private detail")
        ):
            record = self.submit()
        self.assertEqual(record["attempt"]["phase"], "HOLD")
        self.assertIsNone(record["artifact"])
        self.assertIs(record["release"]["released"], False)
        self.assertNotIn("private detail", json.dumps(record))
        self.assertTrue(verify_record(record))

    def test_evidence_without_cleanup_is_still_held(self) -> None:
        with patch.object(self.engine, "remove"):
            record = self.submit()
        self.assertEqual(record["attempt"]["phase"], "HOLD")
        self.assertIs(record["artifact"]["verified"], True)
        self.assertIs(record["release"]["released"], False)
        self.assertTrue(verify_record(record))

    def test_only_the_controller_timeout_may_replace_the_cause_of_a_hold(self) -> None:
        self.engine.timeout = True
        self.engine.on_start = lambda key: recovery.mark_lost(self.db, "worker")
        with patch.object(self.engine, "stop", side_effect=RuntimeError):
            record = self.submit()
        first, second = [e["detail"] for e in record["events"] if e["kind"] == "HOLD"]
        self.assertEqual(
            (first["reason"], second["from"], second["reason"]),
            ("worker lost", "HOLD", attempts.TIMEOUT_HOLD),
        )
        self.assertTrue(verify_record(record))
        for reason, valid in ((attempts.TIMEOUT_HOLD, True), ("other", False)):
            with self.subTest(reason=reason):
                second["reason"] = reason
                record["attempt"]["reason"] = record["release"]["reason"] = reason
                del record["record_digest"]
                record["record_digest"] = (
                    "sha256:" + sha256(canonical(record)).hexdigest()
                )
                self.assertIs(verify_record(record), valid)

    def test_modified_digest_input(self) -> None:
        record = self.submit()
        record["attempt"]["task_id"] = "edited"
        self.assertFalse(verify_record(record))

    def test_rehash_cannot_repair_inconsistent_evidence(self) -> None:
        original = self.submit()
        for path, value in (
            (("artifact", "digest"), "sha256:" + "0" * 64),
            (("attempt", "cleanup", "attempt_id"), "0" * 32),
            (("release", "released"), False),
            (("attempt", "limits", "timeout_s"), 3601),
            (("attempt", "limits", "memory_mb"), 15),
            (("attempt", "limits", "cpus"), 8.01),
            (("attempt", "limits", "pids"), 1.5),
            (("attempt", "limits", "pids"), True),
            (("attempt", "extra"), "unrecognized"),
        ):
            with self.subTest(path=path):
                record = json.loads(json.dumps(original))
                target = record
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                del record["record_digest"]
                record["record_digest"] = (
                    "sha256:" + sha256(canonical(record)).hexdigest()
                )
                self.assertFalse(verify_record(record))
