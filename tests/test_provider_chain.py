"""Verify pinned Bernstein report chains entirely offline, without approving work."""

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu import provider_chain
from roplu.integrations import workflow
from roplu.provisioning.core import Context, digest
from roplu.evidence.records import canonical
from test_provider_workflow import checksum, projection


def reseal(receipt, **changes):
    """Keep the receipt self-consistent so tests exercise semantic checks."""
    facts = {k: v for k, v in receipt.items() if k != "receipt_sha256"} | changes
    return facts | {"receipt_sha256": checksum(facts)}


class ProviderChainTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.inputs = projection(self.root / "reference.json")
        self.draft = self.body("draft", 1)
        self.check = self.body("check", 2, self.draft["output"])
        self.first = self.pin(self.draft, "draft.json")
        self.second = self.pin(self.check, "check.json")

    def body(self, stage, number, previous=None):
        task = self.inputs["task"] | {"id": f"T{number}"}
        job_hash = digest(f"print({stage!r})\n".encode())
        args = self.inputs | {
            "stage_id": stage,
            "accepted": set() if previous is None else {"draft"},
            "task": task,
        }
        assignment = workflow.prepare_assignment(
            **args, input_revision="sha256:" + job_hash
        )
        output = {"stage": stage, "count": 22}
        if previous is not None:
            output["input_sha256"] = checksum(previous)
        ctx = Context(
            platform="aws-ec2" if previous is None else "gcp-compute",
            name=f"roplu-{number:016x}",
            config={"output": "json"},
            directory=self.root,
            test=self.root / "job.py",
            timeout=30,
            plan={
                "key": task["id"],
                "test_sha256": job_hash,
                "assignment_sha256": checksum(assignment),
                "execution": {"scope": "provider", "profile": "isolated-python"},
            },
            state={"output_sha256": checksum(output)},
            phase="closed",
            result="passed",
        )
        return {
            "schema": "roplu.provider-workflow.v1",
            "approved": False,
            "assignment": assignment,
            "receipt": ctx.receipt(),
            "output": output,
        }

    def pin(self, body, name="changed.json"):
        path = self.root / name
        content = {"type": "report", "body": canonical(body).decode()}
        path.write_bytes(canonical(content))
        return path, checksum(content)

    def verify(self, *steps):
        return provider_chain.verify(
            self.inputs["reference"],
            self.inputs["expected_sha256"],
            self.inputs["plan"],
            list(steps),
        )

    def reject_second(self, **changes):
        with self.assertRaises(ValueError):
            self.verify(self.first, self.pin(self.check | changes))

    def test_two_bound_stages_are_repeatable_evidence_only(self):
        observed = self.verify(self.first, self.second)
        self.assertIs(observed["approved"], False)
        self.assertEqual(observed["workflow"], self.inputs["plan"]["workflow"])
        self.assertEqual(observed["reference_sha256"], self.inputs["expected_sha256"])
        self.assertEqual(observed["plan_hash"], self.inputs["plan"]["plan_hash"])
        expected = [
            {
                "stage": body["assignment"]["stage"],
                "task": body["assignment"]["task_id"],
                "platform": body["receipt"]["platform"],
                "run": body["receipt"]["run"],
                "input_sha256": body["output"].get("input_sha256"),
                "output_sha256": checksum(body["output"]),
                "report_sha256": pin,
            }
            for body, (_, pin) in ((self.draft, self.first), (self.check, self.second))
        ]
        self.assertEqual(observed["steps"], expected)
        self.assertEqual(self.verify(self.first, self.second), observed)
        for path, pin in (self.first, self.second):
            self.assertEqual(digest(path.read_bytes()), pin)

    def test_independent_file_and_reference_pins_are_required(self):
        path, pin = self.second
        for bad in ("0" * 64, pin.upper(), "sha256:" + pin):
            with self.subTest(pin=bad), self.assertRaises(ValueError):
                self.verify(self.first, (path, bad))
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaises(ValueError):
            self.verify(self.first, self.second)
        reference = self.inputs["reference"]
        reference.write_bytes(reference.read_bytes() + b"\n")
        with self.assertRaises(ValueError):
            self.verify(self.first, self.pin(self.check))

    def test_empty_missing_reversed_and_non_linear_steps_are_rejected(self):
        # This sibling consumes the last output but depends on draft, not check.
        sibling = self.pin(self.body("other", 3, self.check["output"]), "other.json")
        for sequence in (
            (),
            (self.second,),
            (self.second, self.first),
            (self.first, self.second, sibling),
        ):
            with self.subTest(length=len(sequence)), self.assertRaises(ValueError):
                self.verify(*sequence)

    def test_reused_run_or_task_is_rejected_even_when_resealed(self):
        self.reject_second(
            receipt=reseal(self.check["receipt"], run=self.draft["receipt"]["run"])
        )
        assignment = self.check["assignment"] | {"task_id": "T1"}
        self.reject_second(
            assignment=assignment,
            receipt=reseal(
                self.check["receipt"], assignment_sha256=checksum(assignment)
            ),
        )

    def test_substituted_task_stage_or_assignment_binding_is_rejected(self):
        self.reject_second(assignment=self.check["assignment"] | {"task_id": "T3"})
        self.reject_second(assignment=self.check["assignment"] | {"stage": "other"})
        assignment = self.check["assignment"] | {"approval_gates": []}
        self.reject_second(
            assignment=assignment,
            receipt=reseal(
                self.check["receipt"], assignment_sha256=checksum(assignment)
            ),
        )

    def test_failed_unconfirmed_or_self_approved_reports_are_rejected(self):
        self.reject_second(approved=True)
        for changes in (
            {"approved": True},
            {"phase": "hold"},
            {"result": "unknown"},
            {"run": "roplu-short"},
            {"platform": "local"},
            {"plan_sha256": "invalid"},
            {"evidence_sha256": ""},
            {"assignment_sha256": "f" * 64},
            {"cleanup": "unconfirmed"},
            {"test_sha256": "0" * 64},
            {"execution": {"scope": "provider", "profile": "inventory"}},
        ):
            with self.subTest(changes=changes):
                self.reject_second(receipt=reseal(self.check["receipt"], **changes))

    def test_missing_or_unbound_output_is_rejected(self):
        receipt = self.check["receipt"].copy()
        del receipt["output_sha256"]
        self.reject_second(receipt=reseal(receipt))
        self.reject_second(output=self.check["output"] | {"count": 21})
        self.reject_second(receipt=self.check["receipt"] | {"receipt_sha256": "f" * 64})
        incomplete = self.check.copy()
        del incomplete["output"]
        with self.assertRaises(ValueError):
            self.verify(self.first, self.pin(incomplete))

    def test_root_input_pin_is_optional_but_must_be_a_digest(self):
        for pin in (None, {}, "x", 1, True, "0" * 64):
            output = self.draft["output"] | {"input_sha256": pin}
            receipt = reseal(self.draft["receipt"], output_sha256=checksum(output))
            stage = self.pin(self.draft | {"output": output, "receipt": receipt})
            with self.subTest(pin=pin):
                if pin == "0" * 64:
                    self.assertEqual(
                        self.verify(stage)["steps"][0]["input_sha256"], pin
                    )
                else:
                    with self.assertRaises(ValueError):
                        self.verify(stage)

    def test_valid_output_hash_cannot_replace_stage_or_predecessor_binding(self):
        for output in (
            {"stage": "check"},
            self.check["output"] | {"stage": "other"},
            self.check["output"] | {"input_sha256": self.first[1]},
            self.check["output"] | {"input_sha256": checksum(self.draft["receipt"])},
        ):
            with self.subTest(output=output):
                self.reject_second(
                    output=output,
                    receipt=reseal(
                        self.check["receipt"], output_sha256=checksum(output)
                    ),
                )

    def test_even_pinned_report_must_have_canonical_content_and_body(self):
        text = canonical(self.check).decode()
        contents = [
            {"type": "report", "body": text + "\n"},
            {"type": "report", "body": '{"approved":false,' + text[1:]},
            {"type": "report", "body": text, "approved": True},
            {"type": "log", "body": text},
        ]
        path = self.root / "invalid.json"
        cases = [canonical(content) for content in contents]
        cases.append(self.second[0].read_bytes() + b"\n")
        for i, raw in enumerate(cases):
            path.write_bytes(raw)
            with self.subTest(case=i), self.assertRaises(ValueError):
                self.verify(self.first, (path, digest(raw)))

    def test_cli_prints_only_verified_summary_and_fails_without_partial_output(self):
        plan = self.root / "plan.json"
        plan.write_bytes(canonical(self.inputs["plan"]))
        args = [
            "--reference",
            str(self.inputs["reference"]),
            "--sha256",
            self.inputs["expected_sha256"],
            "--plan",
            str(plan),
        ]
        for path, pin in (self.first, self.second):
            args.extend(["--step", str(path), pin])
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = provider_chain.main(args)
        self.assertEqual(status, 0, err.getvalue())
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(
            json.loads(out.getvalue()), self.verify(self.first, self.second)
        )
        self.second[0].unlink()
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = provider_chain.main(args)
        self.assertEqual(status, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn(str(self.root), err.getvalue())
        self.assertIn("unconfirmed", err.getvalue().lower())
