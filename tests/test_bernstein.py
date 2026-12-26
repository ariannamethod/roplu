"""Check the offline mapping against SQLite exports and synthetic receipts."""

import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu.execution import runner
from roplu.integrations.bernstein import report, task_id, verify_receipt
from roplu.state.config import Config
from roplu.state.db import Database
from roplu.evidence.records import attempt_record, verify_record
from roplu.workers.registry import register
from roplu.execution.workload import demo


def encode(value: dict) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()


def address(content: dict) -> dict:
    data = encode(content)
    return {"size": len(data), "content_hash": "sha256:" + sha256(data).hexdigest()}


class BernsteinTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = Config(Path(folder.name).resolve() / "state")
        self.db = Database(self.cfg.home)
        register(self.db, "node", "worker", "slot")
        self.engine = FakeEngine()
        self.engine.daemon_id = "daemon-π"
        self.task = {"id": "T-1", "status": "in_progress", "title": "Example"}

    def execute(self) -> dict:
        row = runner.submit(
            self.db, self.engine, self.cfg, task_id(self.task), "slot", demo()
        )
        self.attempt = row["id"]
        return attempt_record(self.db, self.attempt)

    def pair(self) -> tuple[dict, dict]:
        record = self.execute()
        content = {"type": "report", "body": encode(record).decode()}
        receipt = {
            "task_id": "T-1",
            "key": "execution-" + self.attempt,
            "artifact_type": "report",
            "version": 2,
            **address(content),
        }
        envelope = report(self.task, record)
        self.assertEqual(
            envelope,
            {
                "schema": "roplu.bernstein.report.v1",
                "attempt_id": self.attempt,
                "task_id": "T-1",
                "key": receipt["key"],
                "decision": "completed",
                "content": content,
                **address(content),
            },
        )
        self.assertTrue(verify_receipt(envelope, receipt, attempt_id=self.attempt))
        return envelope, receipt

    def test_task_projection(self) -> None:
        self.assertEqual(task_id(self.task, version="3.20.0"), "T-1")
        for value in ("", " ", "x" * 65, "a/b", None, 1, True, []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                task_id(self.task | {"id": value})
        for task in (
            {},
            {"id": "T-1"},
            {"status": "in_progress", "task_id": "T-1"},
            self.task | {"task_id": "T-2"},
            self.task | {"taskId": "T-2"},
            self.task | {"status": "completed"},
            self.task | {"status": True},
        ):
            with self.subTest(task=task), self.assertRaises(ValueError):
                task_id(task)

    def test_report_requires_matching_verified_record_and_version(self) -> None:
        record = self.execute()
        self.assertEqual(
            report(self.task, record, version="4.0.0"),
            report(self.task, record, version="3.20.0"),
        )
        self.assertEqual(
            report(self.task, record, version="4.0.4"),
            report(self.task, record, version="4.0.0"),
        )
        for version in (
            "3.19.0",
            "3.20.1",
            "4.0.1",
            "4.0.2",
            "4.0.3",
            "4.0.5",
            "4",
            1,
            None,
        ):
            with self.subTest(version=version):
                with self.assertRaises(ValueError):
                    task_id(self.task, version=version)
                with self.assertRaises(ValueError):
                    report(self.task, record, version=version)
        with self.assertRaises(ValueError):
            report(self.task | {"id": "T-2"}, record)
        with self.assertRaises(ValueError):
            report(self.task, record | {"record_digest": "sha256:" + "0" * 64})

    def test_oversized_content(self) -> None:
        self.engine.daemon_id = "a" * (1 << 18)
        record = self.execute()
        self.assertTrue(verify_record(record))
        self.assertGreater(len(encode(record)), 1 << 20)
        with self.assertRaises(ValueError):
            report(self.task, record)

    def test_failed_but_released(self) -> None:
        self.engine.exit_code = 1
        record = self.execute()
        self.assertTrue(record["release"]["released"])
        self.assertEqual(report(self.task, record)["decision"], "failed")

    def test_unexplained_exit_is_reported_as_unknown(self) -> None:
        self.engine.exit_code = 255
        record = self.execute()
        self.assertTrue(record["release"]["released"])
        self.assertEqual(report(self.task, record)["decision"], "unknown")

    def test_successful_but_held(self) -> None:
        with patch.object(self.engine, "remove"):
            record = self.execute()
        self.assertEqual(record["attempt"]["outcome"], "SUCCEEDED")
        self.assertEqual(report(self.task, record)["decision"], "hold")

    def test_receipt_fields_and_independent_attempt(self) -> None:
        envelope, receipt = self.pair()
        for attempt in ("0" * 32, "", None, True):
            with self.subTest(attempt=attempt):
                self.assertFalse(verify_receipt(envelope, receipt, attempt_id=attempt))
        invalid = {
            "task_id": ["T-2"],
            "key": ["other"],
            "artifact_type": ["file"],
            "version": [True, 0, -1, "1", 1.0],
            "size": [True, receipt["size"] + 1, float(receipt["size"])],
            "content_hash": ["sha256:" + "0" * 64],
        }
        for field, values in invalid.items():
            for value in [None, *values]:
                with self.subTest(field=field, value=value):
                    self.assertFalse(
                        verify_receipt(
                            envelope, receipt | {field: value}, attempt_id=self.attempt
                        )
                    )
            partial = receipt.copy()
            del partial[field]
            self.assertFalse(verify_receipt(envelope, partial, attempt_id=self.attempt))

    def test_report_metadata_and_rehashed_body(self) -> None:
        envelope, receipt = self.pair()
        for field, value in (
            ("schema", "v2"),
            ("decision", "failed"),
            ("attempt_id", "0" * 32),
            ("key", "other"),
            ("task_id", "T-2"),
            ("size", 0),
            ("content_hash", ""),
        ):
            with self.subTest(field=field):
                self.assertFalse(
                    verify_receipt(
                        envelope | {field: value}, receipt, attempt_id=self.attempt
                    )
                )
        original = envelope["content"]
        for content in (
            original | {"type": "file"},
            original | {"body": "{}"},
            original | {"body": original["body"] + " "},
            original | {"body": original["body"].replace("daemon-π", "daemon-β")},
        ):
            changed = address(content)
            self.assertFalse(
                verify_receipt(
                    envelope | {"content": content} | changed,
                    receipt | changed,
                    attempt_id=self.attempt,
                )
            )


class ReportIntegrationTests(unittest.TestCase):
    def setUp(self):
        from tools.check_bernstein import synthetic_attempt
        from roplu.evidence.artifacts import read_bytes
        from types import SimpleNamespace

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name).resolve() / "state")
        self.task = {"id": "review-1", "status": "in_progress"}
        self.attempt = synthetic_attempt(self.db, self.task["id"])
        self.record = attempt_record(self.db, self.attempt)
        self.envelope = report(self.task, self.record)
        self.receipt = {
            "task_id": self.task["id"],
            "key": self.envelope["key"],
            "artifact_type": "report",
            "version": 2,
            "journal_index": 3,
            "journal_event_hash": "0" * 64,
            **address(self.envelope["content"]),
        }
        self.params = dict(
            task_id=self.task["id"],
            attempt_id=self.attempt,
            latest=dict(self.receipt),
            artifact=read_bytes(self.db, self.attempt),
            verdicts=[
                SimpleNamespace(
                    **(self.receipt | {"version": 1, "journal_index": 0}), ok=True
                ),
                SimpleNamespace(**self.receipt, ok=True),
            ],
        )

    def test_verify_current_artifact_and_history(self):
        from roplu.integrations.bernstein import matches_snapshot

        def check(**changes):
            return matches_snapshot(
                self.envelope, self.receipt, **(self.params | changes)
            )

        self.assertTrue(check())
        self.assertFalse(check(artifact=self.params["artifact"] + b"!"))
        self.assertFalse(check(latest=self.receipt | {"journal_index": 2}))
        self.assertFalse(check(latest=self.receipt | {"journal_event_hash": "f" * 64}))
        self.assertFalse(check(latest=self.receipt | {"version": 3}))
        self.assertFalse(check(task_id="other"))
        first, second = self.params["verdicts"]
        for invalid in [
            [],
            [first],
            [second],
            [second, first],
            [first, first, second],
            [None],
        ]:
            self.assertFalse(check(verdicts=invalid))
        first.ok = False
        self.assertFalse(check())
        first.ok = True
        second.content_hash = "other"
        self.assertFalse(check())

    def test_export_and_cli_do_not_dispatch_or_change_task(self):
        from roplu.integrations.bernstein import ReportExporter
        from roplu.integrations.extensions import export_record
        from roplu import cli
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO

        exporter = ReportExporter(self.task, version="3.20.0")
        self.assertEqual(
            export_record(self.record, exporter), encode(self.envelope["content"])
        )
        path = self.db.home / "task.json"
        argv = [
            "--home",
            str(self.db.home),
            "--json",
            "bernstein-report",
            self.attempt,
            "--task-file",
            str(path),
            "--bernstein-version",
            "3.20.0",
        ]
        path.write_bytes(encode(self.task))
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(argv), 0)
        self.assertEqual(json.loads(out.getvalue()), self.envelope)
        self.assertEqual(path.read_bytes(), encode(self.task))
        for bad in (self.task | {"status": "claimed"}, self.task | {"id": "other"}):
            path.write_bytes(encode(bad))
            with redirect_stderr(StringIO()):
                self.assertEqual(cli.main(argv), 2)
        path.write_text('{"id":"other","id":"review-1","status":"in_progress"}')
        with redirect_stderr(StringIO()):
            self.assertEqual(cli.main(argv), 2)
