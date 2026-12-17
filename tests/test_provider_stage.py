"""Exercise operator assignment and evidence commands without an external runtime."""

import json
import unittest
from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from roplu.provisioning import workflow as provider_workflow
from roplu import providers
from roplu.integrations import workflow
from roplu.evidence.records import canonical
from test_provider_workflow import checksum, projection
from tools import provider_stage


class ProviderStageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.inputs = projection(self.root / "reference.json")
        self.plan = self.root / "org kit.json"
        self.task = self.root / "task.json"
        self.job = self.root / "approved test.cjs"
        self.assignment = self.root / "assignment.json"
        self.report = self.root / "report.json"
        self.plan.write_bytes(canonical(self.inputs["plan"]))
        self.task.write_bytes(canonical(self.inputs["task"]))
        self.job.write_bytes(b"require('node:test')('example', () => {});\r\n")
        self.common = {
            "--reference": self.inputs["reference"],
            "--sha256": self.inputs["expected_sha256"],
            "--plan": self.plan,
            "--stage": "check",
            "--accepted": "draft",
            "--task": self.task,
            "--version": "4.0.0",
        }
        self.assign_args = {"--test": self.job, "--out": self.assignment}

    def invoke(self, action, options, *, expected=0, extra=()):
        argv = [action]
        for flag, value in (self.common | options).items():
            argv.extend([flag, str(value)])
        stderr = StringIO()
        with redirect_stderr(stderr):
            status = provider_stage.main(argv + list(extra))
        self.assertEqual(status, expected, stderr.getvalue())

    def launch(self):
        self.invoke("assign", self.assign_args)
        assignment = json.loads(self.assignment.read_bytes())
        plan, raw = providers.prepare("local", {}, self.job, 30, "T1", assignment)
        self.pinned = checksum(plan)
        self.adapter = Mock()
        with (
            patch.object(providers, "driver", return_value=self.adapter),
            redirect_stderr(StringIO()),
        ):
            self.ctx = providers.launch(self.root / "runs", plan, {}, raw, self.pinned)
        self.report_args = {
            "--directory": self.ctx.directory,
            "--assignment": self.assignment,
            "--run": self.ctx.name,
            "--approved-plan": self.pinned,
            "--out": self.report,
        }

    def test_commands_write_exact_assignment_and_report_without_approval(self):
        self.launch()
        expected = workflow.prepare_assignment(
            **self.inputs,
            input_revision="sha256:" + sha256(self.job.read_bytes()).hexdigest(),
        )
        self.assertEqual(self.assignment.read_bytes(), canonical(expected))
        self.invoke("report", self.report_args, extra=("--accepted", "other"))
        envelope = provider_workflow.report(
            self.ctx.directory,
            **self.inputs,
            expected_run=self.ctx.name,
            reviewed_plan_sha256=self.pinned,
            assignment=expected,
        )
        self.assertEqual(self.report.read_bytes(), canonical(envelope))
        for output in (self.assignment, self.report):
            self.assertEqual(output.stat().st_mode & 0o077, 0)
        self.assertIs(envelope["approved"], False)
        self.assertEqual(self.task.read_bytes(), canonical(self.inputs["task"]))
        self.adapter.execute.assert_called_once()
        self.adapter.remove.assert_called_once()

    def test_assignment_refuses_invalid_inputs_before_writing(self):
        for flag, value in (
            ("--sha256", "0" * 64),
            ("--test", self.root / "missing.cjs"),
            ("--plan", self.task),
            ("--version", "4.0.1"),
            ("--accepted", "other"),
            ("--stage", "unknown"),
        ):
            with self.subTest(flag=flag):
                self.invoke("assign", self.assign_args | {flag: value}, expected=2)
                self.assertFalse(self.assignment.exists())
        self.invoke(
            "assign", self.assign_args, expected=2, extra=("--accepted", "check")
        )
        self.assertFalse(self.assignment.exists())

    def test_assign_accepts_only_a_bounded_regular_utf8_file(self):
        link = self.root / "linked.cjs"
        link.symlink_to(self.job)
        self.invoke("assign", self.assign_args | {"--test": link}, expected=2)
        self.assertFalse(self.assignment.exists())
        for data in (b"", b"\xff", b"x" * 262145):
            with self.subTest(length=len(data)):
                self.job.write_bytes(data)
                self.invoke("assign", self.assign_args, expected=2)
                self.assertFalse(self.assignment.exists())
        self.job.write_bytes(b"x" * 262144)
        self.invoke("assign", self.assign_args)
        self.assertEqual(
            json.loads(self.assignment.read_bytes())["input_revision"],
            "sha256:" + sha256(self.job.read_bytes()).hexdigest(),
        )

    def test_reporting_refuses_relabelled_or_missing_evidence(self):
        self.launch()
        for flag, value in (
            ("--run", "roplu-" + "0" * 16),
            ("--approved-plan", checksum(self.ctx.plan | {"timeout": 31})),
            ("--stage", "other"),
            ("--assignment", self.task),
            ("--directory", self.root),
        ):
            with self.subTest(flag=flag):
                self.invoke("report", self.report_args | {flag: value}, expected=2)
                self.assertFalse(self.report.exists())
        (self.ctx.directory / "receipt.json").unlink()
        self.invoke("report", self.report_args, expected=2)
        self.assertFalse(self.report.exists())

    def test_neither_command_can_replace_an_existing_output_or_input(self):
        self.launch()
        self.report.write_bytes(b"keep existing report")
        for action, args in (
            ("assign", self.assign_args),
            ("report", self.report_args),
        ):
            for output in (args["--out"], self.task):
                with self.subTest(action=action, output=output.name):
                    original = output.read_bytes()
                    self.invoke(action, args | {"--out": output}, expected=2)
                    self.assertEqual(output.read_bytes(), original)

    def test_output_link_cannot_redirect_writes(self):
        destination = self.root / "missing.json"
        self.assignment.symlink_to(destination)
        self.invoke("assign", self.assign_args, expected=2)
        self.assertTrue(self.assignment.is_symlink())
        self.assertFalse(destination.exists())
