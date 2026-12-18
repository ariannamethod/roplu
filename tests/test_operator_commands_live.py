"""Exercise operator commands against an opted-in local Docker engine."""

import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from roplu import cli
from roplu.execution import attempts, reservations, workload
from roplu.execution.docker import Docker
from roplu.execution.local_engine import LocalEngine
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.registry import register


@unittest.skipUnless(os.environ.get("ROPLU_DOCKER") == "1", "set ROPLU_DOCKER=1")
class LiveOperatorCommands(unittest.TestCase):
    def test_preflight_candidate_selection_and_junit_report(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            cfg = Config(root / "state")
            code, output = self.command(cfg.home, "--json", "doctor")
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(output)["ready"])
            self.assertFalse(cfg.home.exists(), "doctor initialized controller state")

            source = root / "workload"
            source.mkdir()
            (source / "proof.test.cjs").write_text(
                "require('node:assert/strict').equal(2 + 2, 4);\n",
                encoding="utf-8",
            )
            payload = workload.snapshot(source)
            db = Database(cfg.home)
            register(db, "local", "worker", "busy")
            register(db, "local", "worker", "available")
            engine = Docker()
            blocked = reservations.reserve(
                db,
                "other-task",
                "busy",
                workload.revision(payload),
                IMAGE,
                cfg.limits(),
                engine.daemon_id,
            )

            code, output = self.command(
                cfg.home,
                "--json",
                "run-any",
                str(source),
                "--resource",
                "busy",
                "--resource",
                "available",
                "--task",
                "ci-proof",
            )
            row = json.loads(output)
            self.assertEqual(code, 0, row)
            self.assertEqual(row["resource_id"], "available")
            self.assertEqual(row["phase"], "RELEASED")
            self.assertEqual(row["outcome"], "SUCCEEDED")
            self.assertEqual(attempts.fetch(db, blocked)["phase"], "RESERVED")

            observer = LocalEngine()
            self.assertEqual(observer.daemon_id, row["daemon_id"])
            self.assertEqual(
                observer.command(
                    "container",
                    "ls",
                    "-a",
                    "--no-trunc",
                    "--filter",
                    f"name=^/roplu-{row['id']}$",
                    "--format",
                    "{{.ID}}",
                ),
                "",
            )
            observer.verify()

            code, output = self.command(cfg.home, "junit-report", row["id"])
            self.assertEqual(code, 0)
            report = ElementTree.fromstring(output)
            self.assertEqual(report.attrib["tests"], "1")
            self.assertEqual(report.attrib["failures"], "0")
            self.assertEqual(report.attrib["errors"], "0")
            case = report.find("testsuite/testcase")
            self.assertIsNotNone(case)
            self.assertEqual(case.attrib["name"], "ci-proof")
            self.assertIn(row["id"], case.findtext("system-out", ""))

    def command(self, home: Path, *args: str) -> tuple[int, str]:
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = cli.main(["--home", str(home), *args])
        self.assertEqual(error.getvalue(), "", error.getvalue())
        return code, output.getvalue()
