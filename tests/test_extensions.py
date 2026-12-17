"""Check the v1 extension contracts without contacting a Docker daemon."""

import csv
import io
import unittest
from hashlib import sha256
from inspect import signature
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from fake_engine import FakeEngine
from roplu.execution import runner
from roplu.execution.backend import Backend
from roplu.state.config import Config
from roplu.state.db import Database
from roplu.execution.docker import Docker
from roplu.integrations.exporters import JsonLinesExporter, SummaryCsvExporter
from roplu.integrations.extensions import Exporter, export_record
from roplu.evidence.records import attempt_record, canonical, verify_record
from roplu.workers.registry import register
from roplu.execution.workload import demo


class Probe:
    api_version = 1
    name = "probe"

    def __init__(self) -> None:
        self.encode = Mock(return_value=b"data")


class BackendTests(unittest.TestCase):
    def test_v1_shape(self) -> None:
        # Static checking covers daemon_id, an instance attribute in both classes.
        backends: tuple[type[Backend], ...] = (Docker, FakeEngine)
        for backend in backends:
            for method in ("create", "start", "inspect", "stop", "remove"):
                with self.subTest(backend=backend.__name__, method=method):
                    expected = signature(getattr(Backend, method))
                    self.assertEqual(signature(getattr(backend, method)), expected)


class ExporterTests(unittest.TestCase):
    def setUp(self) -> None:
        root = self.enterContext(TemporaryDirectory())
        self.cfg = Config(Path(root).resolve() / "state")
        self.db = Database(self.cfg.home)
        register(self.db, "node", "worker", "slot")
        self.engine = FakeEngine()

    def submit(self) -> dict:
        row = runner.submit(self.db, self.engine, self.cfg, "task", "slot", demo())
        record = attempt_record(self.db, row["id"])
        self.assertTrue(verify_record(record))
        return record

    def test_reference_exporters(self) -> None:
        for exporter, name in (
            (JsonLinesExporter(), "jsonl"),
            (SummaryCsvExporter(), "csv"),
        ):
            with self.subTest(name=name):
                self.assertIsInstance(exporter, Exporter)
                self.assertEqual(exporter.name, name)
                self.assertIs(type(exporter.api_version), int)
                self.assertEqual(exporter.api_version, 1)

    def test_json_lines_includes_complete_record(self) -> None:
        record = self.submit()
        expected = canonical(record) + b"\n"
        self.assertEqual(export_record(record, JsonLinesExporter()), expected)

    def test_summary_preserves_release_and_hold(self) -> None:
        released = self.submit()
        with patch.object(self.engine, "inspect", side_effect=RuntimeError):
            held = self.submit()
        header = "task_id,attempt_id,worker_id,resource_id,phase,outcome,artifact_digest,record_digest,released"
        for record, phase, outcome, digest, flag in (
            (released, "RELEASED", "SUCCEEDED", released["artifact"]["digest"], "true"),
            (held, "HOLD", "", "", "false"),
        ):
            with self.subTest(phase=phase):
                data = export_record(record, SummaryCsvExporter())
                self.assertTrue(data.endswith(b"\n"))
                self.assertNotIn(b"\r", data)
                rows = list(csv.reader(io.StringIO(data.decode("utf-8"))))
                expected = [
                    "task",
                    record["attempt"]["id"],
                    "worker",
                    "slot",
                    phase,
                    outcome,
                    digest,
                    record["record_digest"],
                    flag,
                ]
                self.assertEqual(rows, [header.split(","), expected])

    def test_rejects_stale_digest_and_rehashed_inconsistency_before_encoding(
        self,
    ) -> None:
        record = self.submit()
        exporter = Probe()
        record["release"]["released"] = False
        with self.assertRaises(ValueError):
            export_record(record, exporter)
        del record["record_digest"]
        record["record_digest"] = "sha256:" + sha256(canonical(record)).hexdigest()
        with self.assertRaises(ValueError):
            export_record(record, exporter)
        exporter.encode.assert_not_called()

    def test_invalid_metadata_never_calls_encoder(self) -> None:
        record = self.submit()
        for version, name in (
            (2, "probe"),
            (True, "probe"),
            (1.0, "probe"),
            ("1", "probe"),
            (1, ""),
            (1, "two words"),
            (1, "a/b"),
        ):
            with self.subTest(version=version, name=name):
                exporter = Probe()
                exporter.name = name
                with (
                    patch.object(exporter, "api_version", version),
                    self.assertRaises(ValueError),
                ):
                    export_record(record, exporter)
                exporter.encode.assert_not_called()

    def test_summary_rejects_formula_prefixes(self) -> None:
        record = self.submit()
        for prefix in "=+-@":
            with self.subTest(prefix=prefix):
                record["attempt"]["task_id"] = prefix + "1"
                del record["record_digest"]
                record["record_digest"] = (
                    "sha256:" + sha256(canonical(record)).hexdigest()
                )
                with self.assertRaises(ValueError):
                    export_record(record, SummaryCsvExporter())

    def test_encoder_cannot_mutate_source(self) -> None:
        class Editor:
            api_version = 1
            name = "editor"

            def encode(self, record: dict) -> bytes:
                record["events"][0]["detail"]["edited"] = True
                record["attempt"].clear()
                return b"edited"

        record = self.submit()
        before = canonical(record)
        self.assertEqual(export_record(record, Editor()), b"edited")
        self.assertEqual(canonical(record), before)

    def test_output_type_and_size(self) -> None:
        record = self.submit()
        exporter = Probe()
        limit = 1024 * 1024
        exporter.encode.return_value = b"x" * limit
        self.assertEqual(export_record(record, exporter), b"x" * limit)
        for value in (b"", b"x" * (limit + 1), "text", bytearray(b"x"), None):
            with self.subTest(kind=type(value).__name__):
                exporter.encode.return_value = value
                with self.assertRaises(ValueError):
                    export_record(record, exporter)

    def test_exporter_exception_propagates(self) -> None:
        record = self.submit()
        exporter = Probe()
        failure = RuntimeError("encoder failed")
        exporter.encode.side_effect = failure
        with self.assertRaises(RuntimeError) as caught:
            export_record(record, exporter)
        self.assertIs(caught.exception, failure)
