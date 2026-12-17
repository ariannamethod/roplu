"""Offline Yople and Org Kit projections with a real local journal and a stub provider."""

import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from roplu.provisioning import workflow as provider_workflow
from roplu import providers
from roplu.integrations import workflow
from roplu.evidence.records import canonical


def checksum(document):
    return sha256(canonical(document)).hexdigest()


def projection(reference):
    rows = [
        dict(
            id=key,
            depends_on=dependencies,
            role="tester",
            timeout_seconds=30,
            approval_gates=["review"],
        )
        for key, dependencies in (
            ("draft", []),
            ("check", ["draft"]),
            ("other", ["draft"]),
        )
    ]
    stages = []
    for row in rows:
        stage = row | {"role_known": True}
        stages.append(stage | {"stage_sha256": checksum(stage)})
    plan = dict(
        schema="bernstein.org-kit.workflow-plan.v1",
        workflow="example",
        stages=stages,
        execution_order=[row["id"] for row in rows],
        completion_nodes=["check"],
    )
    plan["plan_hash"] = checksum(plan)
    reference.write_bytes(
        canonical(
            dict(
                kind="graph",
                id=plan["workflow"],
                mode="reference-only",
                version=1,
                plan_hash=plan["plan_hash"],
                completion_nodes=plan["completion_nodes"],
                stages=rows,
            )
        )
    )
    return dict(
        reference=reference,
        expected_sha256=sha256(reference.read_bytes()).hexdigest(),
        plan=plan,
        stage_id="check",
        accepted={"draft"},
        task=dict(id="T1", role="tester", status="in_progress"),
        version="4.0.0",
    )


class ProviderWorkflowTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.inputs = projection(root / "reference.json")
        job = root / "input.cjs"
        job.write_bytes(b"require('node:test')('example', () => {});\r\n")
        self.assignment = workflow.prepare_assignment(
            **self.inputs,
            input_revision="sha256:" + sha256(job.read_bytes()).hexdigest(),
        )
        plan, data = providers.prepare("local", {}, job, 30, "T1", self.assignment)
        self.pinned = checksum(plan)
        self.adapter = Mock()
        with patch.object(providers, "driver", return_value=self.adapter):
            self.ctx = providers.launch(root / "runs", plan, {}, data, self.pinned)
        self.receipt = self.ctx.directory / "receipt.json"

    def report(self, **changes):
        args = dict(
            **self.inputs,
            expected_run=self.ctx.name,
            reviewed_plan_sha256=self.pinned,
            assignment=self.assignment,
        )
        return provider_workflow.report(self.ctx.directory, **(args | changes))

    def test_report_is_repeatable_and_carries_evidence_without_approval(self):
        envelope = self.report()
        self.assertEqual(self.report(accepted={"draft", "other"}), envelope)
        body = {
            "schema": "roplu.provider-workflow.v1",
            "assignment": self.assignment,
            "receipt": json.loads(self.receipt.read_bytes()),
            "approved": False,
        }
        content = {"type": "report", "body": canonical(body).decode()}
        self.assertEqual(
            envelope,
            {
                "task_id": "T1",
                "key": "provider-" + self.ctx.name,
                "content": content,
                "content_hash": "sha256:" + checksum(content),
                "size": len(canonical(content)),
                "approved": False,
            },
        )
        self.assertIs(envelope["approved"], False)
        self.assertEqual(self.inputs["task"]["status"], "in_progress")
        self.adapter.execute.assert_called_once()
        self.adapter.remove.assert_called_once()

    def test_refuse_wrong_run_plan_task_or_projection(self):
        task = self.inputs["task"]
        for change in (
            {"expected_run": "roplu-" + "0" * 16},
            {"reviewed_plan_sha256": checksum(self.ctx.plan | {"timeout": 31})},
            {"plan": self.inputs["plan"] | {"completion_nodes": ["other"]}},
            {"assignment": self.assignment | {"approval_gates": []}},
            {"task": task | {"id": "T2"}},
            {"task": task | {"role": "writer"}},
            {"task": task | {"status": "claimed"}},
            {"version": "4.0.1"},
            {"accepted": set()},
            {"accepted": {"draft", "check"}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.report(**change)

    def test_same_role_fresh_assignment_cannot_relabel_a_previous_run(self):
        sibling = workflow.prepare_assignment(
            **(self.inputs | {"stage_id": "other"}),
            input_revision=self.assignment["input_revision"],
        )
        with self.assertRaises(ValueError):
            self.report(stage_id="other", assignment=sibling)

    def test_identical_projection_with_different_reference_bytes_is_rejected(self):
        path = self.inputs["reference"]
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaises(ValueError):
            self.report()

    def test_retained_input_requires_the_exact_reviewed_bytes(self):
        path = self.ctx.test
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
        with self.assertRaises(ValueError):
            self.report()

    def test_an_internally_consistent_journal_cannot_change_task_key_or_input(self):
        original = self.ctx.plan
        for change in ({"key": "T2"}, {"test_sha256": sha256(b"other").hexdigest()}):
            self.ctx.plan = original | change
            self.ctx.save()
            self.receipt.write_bytes(canonical(self.ctx.receipt()))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.report(reviewed_plan_sha256=checksum(self.ctx.plan))

    def test_new_journal_evidence_invalidates_an_old_valid_receipt(self):
        self.ctx.save(result_sha256=sha256(b"updated evidence").hexdigest())
        with self.assertRaises(ValueError):
            self.report()

    def test_missing_or_modified_receipt_cannot_be_recreated_by_reporting(self):
        self.receipt.unlink()
        with self.assertRaises(ValueError):
            self.report()
        self.assertFalse(self.receipt.exists())
        observed = self.ctx.receipt()
        for change in ({"run": "roplu-" + "1" * 16}, {"approved": True}):
            facts = observed | change
            del facts["receipt_sha256"]
            self.receipt.write_bytes(
                canonical(facts | {"receipt_sha256": checksum(facts)})
            )
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.report()

    def test_matching_receipt_still_requires_pass_and_confirmed_cleanup(self):
        for phase, result in (
            ("closed", "failed"),
            ("closed", "unknown"),
            ("hold", "passed"),
            ("removing", "passed"),
        ):
            self.ctx.phase, self.ctx.result = phase, result
            self.ctx.save()
            self.receipt.write_bytes(canonical(self.ctx.receipt()))
            with (
                self.subTest(phase=phase, result=result),
                self.assertRaises(ValueError),
            ):
                self.report()
