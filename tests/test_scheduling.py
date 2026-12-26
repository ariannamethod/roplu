"""Durable wall-clock occurrences and fail-closed recovery with a local engine fixture."""

import json
import shutil
import subprocess
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine
from deployment.integrations.prepare_manifest import prepare
from deployment.integrations.verify_job import verify
from roplu.evidence import artifacts, records
from roplu.workers import registry
from roplu.execution import runner, workload
from roplu.state.config import Config
from roplu.state.db import Database
from roplu.workers.scheduling import (
    ReviewedTest,
    UnresolvedOccurrence,
    occurrence_id,
    run_occurrence,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEDULED = datetime(2030, 1, 2, 8, tzinfo=UTC)


class SchedulingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.cfg = Config(self.root / "home")
        self.db = Database(self.cfg.home)
        registry.register(self.db, "node", "worker", "slot")
        self.backend = FakeEngine()
        folder = self.root / "tests"
        folder.mkdir()
        for filename, code in json.loads(workload.demo()).items():
            (folder / filename).write_text(code)
        self.job = ReviewedTest(
            "nightly", "slot", folder, workload.revision(workload.demo())
        )

    def invoke(self, **kwargs):
        return run_occurrence(self.cfg, self.backend, self.job, SCHEDULED, **kwargs)

    def export(self, record):
        key = record["attempt"]["id"]
        (self.root / "record.json").write_bytes(records.canonical(record))
        (self.root / "artifact.json").write_bytes(artifacts.read_bytes(self.db, key))
        return self.root, key, record["record_digest"]

    def test_utc_retry_and_next_minute(self):
        row = self.invoke()
        self.assertTrue(records.verify_record(row))
        local = SCHEDULED.astimezone(timezone(timedelta(hours=2)))
        self.assertEqual(row, run_occurrence(self.cfg, self.backend, self.job, local))
        second = run_occurrence(
            self.cfg, self.backend, self.job, SCHEDULED + timedelta(minutes=1)
        )
        self.assertNotEqual(second["attempt"]["id"], row["attempt"]["id"])
        self.assertEqual(self.backend.calls.count("start"), 2)

    def test_reject_unsafe_occurrence_or_changed_sources_before_claim(self):
        for bad in (SCHEDULED.replace(tzinfo=None), SCHEDULED.replace(second=1), None):
            with self.assertRaises(ValueError):
                occurrence_id(self.job.name, bad)
        with self.assertRaises(UnresolvedOccurrence):
            self.invoke(recover_only=True)
        (self.job.directory / "new.test.cjs").write_text("unused")
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertEqual(self.backend.calls, [])
        (self.job.directory / "new.test.cjs").unlink()
        self.invoke()

    def test_concurrent_delivery_cannot_compete(self):
        def during_start(_key):
            with self.assertRaises(BlockingIOError):
                self.invoke()

        self.backend.on_start = during_start
        self.invoke()
        self.assertEqual(self.backend.calls.count("start"), 1)

    def test_lost_submit_response_recovers_original_without_sources(self):
        original = runner.submit

        def interrupted(*args, **kwargs):
            original(*args, **kwargs)
            raise ConnectionError("reply lost")

        with patch.object(runner, "submit", side_effect=interrupted):
            with self.assertRaises(ConnectionError):
                self.invoke()
        shutil.rmtree(self.job.directory)
        record = self.invoke(recover_only=True)
        self.assertEqual(record["attempt"]["outcome"], "SUCCEEDED")
        self.assertEqual(self.invoke(), record)
        self.assertEqual(self.backend.calls.count("start"), 1)

    def test_disconnect_after_scheduling_commit_never_resubmits(self):
        task = occurrence_id(self.job.name, SCHEDULED)
        marker = "schedule.v1." + task
        original_write = Database.write

        def read_intent():
            with Database(self.cfg.home, initialize=False).read() as conn:
                intent = conn.execute(
                    "SELECT value FROM settings WHERE key=?", (marker,)
                ).fetchone()
                self.assertIsNotNone(intent)
                count = conn.execute(
                    "SELECT COUNT(*) FROM attempts WHERE task_id=?", (task,)
                ).fetchone()[0]
                self.assertEqual(count, 0)
                return intent["value"]

        @contextmanager
        def disconnect_after_commit(db):
            with original_write(db) as conn:
                yield conn
            # A separate connection must see the durable intent before the fault.
            read_intent()
            raise TimeoutError("lost scheduling commit acknowledgement")

        with patch.object(runner, "submit") as submit:
            with patch.object(Database, "write", disconnect_after_commit):
                with self.assertRaisesRegex(TimeoutError, "lost scheduling commit"):
                    self.invoke()
            saved = read_intent()
            for recover_only in (False, True, False):
                with self.subTest(recover_only=recover_only):
                    with self.assertRaises(UnresolvedOccurrence):
                        self.invoke(recover_only=recover_only)
                    self.assertEqual(read_intent(), saved)
            submit.assert_not_called()
        self.assertEqual(self.backend.calls, [])

    def test_stored_output_survives_source_cleanup_and_reopen(self):
        record = self.invoke()
        key = record["attempt"]["id"]
        original = artifacts.read_bytes(self.db, key)
        self.assertTrue(original)
        shutil.rmtree(self.job.directory)
        reopened = Database(self.cfg.home, initialize=False)
        self.assertEqual(artifacts.read_bytes(reopened, key), original)
        self.assertEqual(self.invoke(recover_only=True), record)
        self.assertEqual(self.backend.calls.count("start"), 1)

        # An existing row of the expected length is insufficient evidence.
        changed = bytes([original[0] ^ 1]) + original[1:]
        with reopened.write() as conn:
            conn.execute(
                "UPDATE artifacts SET body=? WHERE attempt_id=?", (changed, key)
            )
        with self.assertRaises(ValueError):
            artifacts.read_bytes(reopened, key)
        self.assertEqual(self.backend.calls.count("start"), 1)

    def test_missing_attempt_never_resubmits(self):
        with patch.object(runner, "submit", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.invoke()
        with self.assertRaises(UnresolvedOccurrence):
            self.invoke()
        self.assertEqual(self.backend.calls, [])

    def test_missing_reply_does_not_adopt_an_unrelated_matching_task(self):
        with patch.object(runner, "submit", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.invoke()
        runner.submit(
            self.db,
            self.backend,
            self.cfg,
            occurrence_id("nightly", SCHEDULED),
            "slot",
            workload.demo(),
        )
        with self.assertRaises(UnresolvedOccurrence):
            self.invoke(recover_only=True)
        self.assertEqual(self.backend.calls.count("start"), 1)

    def test_changed_identity_and_duplicate_history_block_recovery(self):
        self.invoke()
        for changed in [
            replace(self.job, slot="other"),
            replace(self.job, input_revision="sha256:" + "b" * 64),
        ]:
            with self.assertRaises(UnresolvedOccurrence):
                run_occurrence(self.cfg, self.backend, changed, SCHEDULED)
        self.backend.daemon_id = "other"
        with self.assertRaises(UnresolvedOccurrence):
            self.invoke()
        self.backend.daemon_id = "test-daemon"
        runner.submit(
            self.db,
            self.backend,
            self.cfg,
            occurrence_id("nightly", SCHEDULED),
            "slot",
            workload.demo(),
        )
        with self.assertRaises(UnresolvedOccurrence):
            self.invoke()
        self.assertEqual(self.backend.calls.count("start"), 2)

    def test_missing_intent_with_existing_attempt_is_ambiguous(self):
        runner.submit(
            self.db,
            self.backend,
            self.cfg,
            occurrence_id("nightly", SCHEDULED),
            "slot",
            workload.demo(),
        )
        with self.assertRaises(UnresolvedOccurrence):
            self.invoke()
        self.assertEqual(self.backend.calls.count("start"), 1)

    def test_lost_cleanup_reply_is_held_then_reconciled(self):
        remove = self.backend.remove

        def lost(*args):
            remove(*args)
            raise TimeoutError

        with patch.object(self.backend, "remove", side_effect=lost):
            held = self.invoke()
        self.assertEqual(held["attempt"]["phase"], "HOLD")
        with self.assertRaises(ValueError):
            verify(*self.export(held))
        row = self.invoke(recover_only=True)
        self.assertEqual(row["attempt"]["phase"], "RELEASED")
        self.assertEqual(held["attempt"]["id"], row["attempt"]["id"])
        self.assertEqual(held["artifact"], row["artifact"])
        self.assertEqual(self.backend.calls.count("start"), 1)

    def test_stale_worker_does_not_gain_a_heartbeat(self):
        registry.heartbeat(self.db, "worker", "UNHEALTHY")
        with self.assertRaises(ValueError):
            self.invoke()
        registry.heartbeat(self.db, "worker")
        with self.assertRaises(UnresolvedOccurrence):
            self.invoke()
        self.assertEqual(self.backend.calls, [])

    def test_failed_test_terminal_is_not_rescheduled_or_certified(self):
        self.backend.exit_code = 1
        row = self.invoke()
        self.assertEqual(row["attempt"]["outcome"], "FAILED")
        self.assertEqual(row, self.invoke())
        with self.assertRaises(ValueError):
            verify(*self.export(row))
        self.assertEqual(self.backend.calls.count("start"), 1)

    def test_batch_verifies_artifact_and_record_independently(self):
        row = self.invoke()
        folder, key, digest = self.export(row)
        receipt = json.loads(verify(folder, key, digest))
        self.assertEqual(
            set(receipt),
            {"schema", "artifact_digest", "record_digest", "outcome", "released"},
        )
        self.assertEqual(receipt["record_digest"], digest)
        for wrong in [(folder, "f" * 32, digest), (folder, key, "sha256:" + "0" * 64)]:
            with self.assertRaises(ValueError):
                verify(*wrong)
        (folder / "artifact.json").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            verify(folder, key, digest)
        self.export(row)
        (folder / "record.json").write_text('{"schema":1,"schema":2}')
        with self.assertRaises(ValueError):
            verify(folder, key, digest)
        with self.db.write() as conn:
            conn.execute("UPDATE artifacts SET body=?", (b"changed",))
        with self.assertRaises(UnresolvedOccurrence):
            self.invoke()

    @unittest.skipUnless(shutil.which("node"), "Node 22+ required")
    def test_manifest_profile_runs_fixed_test_on_inert_data(self):
        source = ROOT / "deployment/integrations/manifest.example.json"
        for valid in (True, False):
            if not valid:
                data = json.loads(source.read_bytes())
                data["files"][0]["name"] = "bad/'name"
                source = self.root / "bad.json"
                source.write_text(json.dumps(data))
            folder = self.root / str(valid)
            expected = prepare(source, folder)
            payload = workload.snapshot(folder)
            self.assertEqual(workload.revision(payload), expected)
            result = subprocess.run(
                [shutil.which("node"), ROOT / "src/roplu/worker.cjs"],
                input=payload,
                cwd=self.root,
                timeout=15,
                env={"ROPLU_TIMEOUT_S": "10"},
            )
            self.assertEqual(result.returncode, 0 if valid else 1)
