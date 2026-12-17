"""Synthetic catalog and compiler projections. No installed add-ons needed."""

import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.state.db import Database
from roplu.evidence.records import attempt_record
from roplu.integrations.workflow import link_report, prepare_assignment
from tools.check_bernstein import synthetic_attempt


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        db = Database(root / "state")
        attempt = synthetic_attempt(db, "T1")
        self.path = root / "reference.json"
        rows = []
        for name, needs in [
            ("draft", []),
            ("check", ["draft"]),
            ("sibling", ["draft"]),
        ]:
            rows.append(
                {
                    "id": name,
                    "role": "tester",
                    "depends_on": needs,
                    "timeout_seconds": 30,
                    "approval_gates": ["review"],
                }
            )
        stages = []
        for row in rows:
            stage = row | {"role_known": True}
            stages.append(stage | {"stage_sha256": digest(stage)})
        plan = {
            "schema": "bernstein.org-kit.workflow-plan.v1",
            "workflow": "example",
            "stages": stages,
            "execution_order": ["draft", "check", "sibling"],
            "completion_nodes": ["check"],
        }
        plan["plan_hash"] = digest(plan)
        self.view = {
            "kind": "graph",
            "id": "example",
            "mode": "reference-only",
            "version": 1,
            "plan_hash": plan["plan_hash"],
            "completion_nodes": ["check"],
            "stages": rows,
        }
        self.path.write_text(json.dumps(self.view))
        self.params = dict(
            expected_sha256=sha256(self.path.read_bytes()).hexdigest(),
            plan=plan,
            stage_id="check",
            accepted={"draft"},
            task={"id": "T1", "role": "tester", "status": "in_progress"},
            record=attempt_record(db, attempt),
            attempt_id=attempt,
            input_revision="a" * 40,
            version="4.0.0",
        )

        self.params["saved_assignment"] = prepare_assignment(
            self.path,
            **{
                k: v
                for k, v in self.params.items()
                if k not in ("record", "attempt_id")
            },
        )

    def test_never_relabel_a_same_role_attempt(self):
        with self.assertRaisesRegex(ValueError, "assignment changed"):
            link_report(self.path, **(self.params | {"stage_id": "sibling"}))
        current = link_report(
            self.path, **(self.params | {"accepted": {"draft", "sibling"}})
        )
        self.assertEqual(current["accepted_predecessors"], ["draft"])

    def test_completed_execution_cannot_approve_stage(self):
        link = link_report(self.path, **self.params)
        self.assertEqual(link["decision"], "completed")
        self.assertEqual(link["approval_gates"], ["review"])
        self.assertEqual(link["attempt_id"], self.params["attempt_id"])
        self.assertFalse(link["approved"])

    def test_reject_wrong_projection_or_ownership(self):
        for change in [
            {"version": "4.0.2"},
            {"input_revision": "b" * 40},
            {"attempt_id": "other"},
            {"task": self.params["task"] | {"role": "other"}},
            {"task": self.params["task"] | {"id": "T2"}},
            {"task": self.params["task"] | {"status": "claimed"}},
            {"expected_sha256": None},
            {"expected_sha256": "0" * 64},
            {"accepted": set()},
            {"accepted": {"wrong"}},
            {"accepted": {"draft", "check"}},
            {"stage_id": "unknown"},
            {"plan": self.params["plan"] | {"workflow_sha256": "changed"}},
        ]:
            with self.subTest(fields=list(change)), self.assertRaises(ValueError):
                link_report(self.path, **(self.params | change))

    def test_separate_raw_and_semantic_checks(self):
        self.path.write_bytes(self.path.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            link_report(self.path, **self.params)
        for change in [
            {"mode": "execute"},
            {"version": True},
            {"plan_hash": "x"},
            {"completion_nodes": []},
            {
                "stages": [
                    self.view["stages"][0],
                    self.view["stages"][1] | {"approval_gates": []},
                ]
            },
        ]:
            self.path.write_text(json.dumps(self.view | change))
            self.params["expected_sha256"] = sha256(self.path.read_bytes()).hexdigest()
            with self.subTest(fields=list(change)), self.assertRaises(ValueError):
                link_report(self.path, **self.params)
