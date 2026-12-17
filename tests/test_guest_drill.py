"""Exercise failed guest recovery with disposable local files and no provider calls."""

import asyncio
import base64
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zlib

from roplu.provisioning import guest_agent as agent
from roplu.provisioning.drivers import island as island
from roplu import providers
from roplu.integrations import workflow
from roplu.provisioning.core import Context, digest
from roplu.evidence.records import canonical
from test_provider_output import SETTINGS, frames
from tools import guest_drill as drill


def checksum(value):
    return digest(canonical(value))


def restore(challenge="1" * 16, previous="2" * 64):
    good = int(int(challenge[0], 16) % 2 == 0)
    candidates = ["CORRUPT", "CORRUPT"]
    candidates[good] = "VALID"
    choice = "AB"[good]
    return dict(
        stage=drill.STAGES[1],
        challenge=challenge,
        model=agent.MODEL,
        engine=agent.ENGINE,
        arch="x86_64",
        model_sha256=agent.ASSETS["model.gguf"][1],
        boot="a" * 24,
        inference="guest-cpu",
        count=22,
        rows=agent.inventory(),
        digest=checksum(agent.inventory()),
        candidates=candidates,
        input_sha256=previous,
        trace=[
            dict(token=choice, tool="restore_" + choice, ms=1, prompt="0" * 64),
            dict(token="A", tool="integrity_check", ms=1, prompt="1" * 64),
        ],
    )


def setup_refused(c):
    class ServiceError(Exception):
        pass

    c.save(creating=True, network="fixture", subnet="fixture", pending=None)
    raise ServiceError("synthetic setup refusal")


def graph(path):
    stages = []
    ids = [*drill.STAGES, "verify-secrets-and-boundaries", "dr-readiness-receipt"]
    for n, stage in enumerate(ids):
        row = dict(
            id=stage,
            role="tech-automations",
            role_known=True,
            depends_on=[ids[n - 1]] if n else [],
            timeout_seconds=600,
            approval_gates=[],
        )
        stages.append(row | dict(stage_sha256=checksum(row)))
    plan = dict(
        schema="bernstein.org-kit.workflow-plan.v1",
        workflow=drill.GRAPH,
        execution_order=ids,
        stages=stages,
        completion_nodes=ids[-1:],
    )
    plan["plan_hash"] = checksum(plan)
    path.write_bytes(
        canonical(
            dict(
                kind="graph",
                mode="reference-only",
                version=1,
                id=drill.GRAPH,
                plan_hash=plan["plan_hash"],
                stages=stages,
                completion_nodes=ids[-1:],
            )
        )
    )
    return plan


class Fixture(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.reference = self.home / "reference.json"
        self.graph = graph(self.reference)
        self.pin = digest(self.reference.read_bytes())
        self.config = dict(**SETTINGS["aws-ec2"], mode="guest-agent", output="json")
        self.enterContext(
            patch.object(Context, "command", side_effect=AssertionError("offline"))
        )

    def simulated_run(self, plan, execute=None, provision=None):
        def fail(c):
            island.observe(c, island.marker(c) + " FAIL")

        n = drill.CLOUDS.index(plan["platform"])
        counters = (
            ("live", "vpc", "subnet", "volume", "interface", "gateway"),
            ("vm", "disk", "https", "out", "in", "sub", "net", "ephemeral_ipv4"),
            (
                "live",
                "boot",
                "history",
                "network",
                "subnet",
                "gateway" if "address" in self.config else "nat",
            ),
        )[n]
        with (
            patch.object(
                island, "provision", provision or (lambda c: c.save(creating=True))
            ),
            patch.object(island, "execute", execute or fail),
            patch.object(
                island,
                "remove",
                lambda c: c.save(remaining=dict.fromkeys(counters, 0)),
            ),
            redirect_stderr(StringIO()),
        ):
            return providers.launch(
                self.home / "runs",
                plan,
                self.config,
                (self.home / f"mission{n}.json").read_bytes(),
                checksum(plan),
            )


class FailureEvidenceTests(Fixture):
    def setUp(self):
        super().setUp()
        # Only the file-based checks are under test. No optional runtime required.
        self.board = object.__new__(drill.Drill)
        self.board.home = self.home
        self.inputs = dict(
            reference=self.reference,
            expected_sha256=self.pin,
            plan=self.graph,
            stage_id=drill.STAGES[0],
            accepted=set(),
            task=dict(id="T1", status="in_progress", role="tech-automations"),
            version="4.0.0",
        )
        mission = dict(stage=drill.STAGES[0], challenge="a" * 16)
        path = self.home / "mission0.json"
        path.write_bytes(canonical(mission))
        assignment = workflow.prepare_assignment(
            **self.inputs, input_revision="sha256:" + checksum(mission)
        )
        plan, _ = providers.prepare("aws-ec2", self.config, path, 540, "T1", assignment)
        (self.home / "assignment0.json").write_bytes(canonical(assignment))
        (self.home / "plan0.json").write_bytes(canonical(plan))
        self.ctx = self.simulated_run(plan)
        self.pin = checksum(plan)
        self.receipt = self.ctx.directory / "receipt.json"

    def check(self, **changes):
        params = dict(n=0, run=self.ctx.name, approved=self.pin, inputs=self.inputs)
        return self.board._failed_receipt(**(params | changes))

    def test_original_failure_survives_launcher_upgrade(self):
        with patch.object(drill.provider_guest, "source", return_value=b"different"):
            self.assertEqual(self.check(), self.ctx.receipt())
        self.assertEqual(self.check()["result"], "failed")
        self.assertIs(self.check()["approved"], False)

    def test_refuse_wrong_stage_run_operation_or_approval(self):
        for args in (
            dict(n=1),
            dict(approved="0" * 64),
            dict(run="../" + self.ctx.name),
            dict(run="roplu-" + "0" * 16),
            dict(inputs=self.inputs | {"task": self.inputs["task"] | {"id": "T2"}}),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.check(**args)
        next((self.home / "runs").glob("*.run")).write_text("roplu-" + "0" * 16)
        with self.assertRaises(ValueError):
            self.check()

    def test_refuse_conflicting_success_or_receipt_on_board(self):
        for path in (
            self.home / "report0.json",
            self.home / "receipt0.json",
            self.ctx.directory / "output.json",
        ):
            path.write_bytes(b"{}")
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.check()
            path.unlink()

    def test_refuse_missing_or_changed_artifact(self):
        for path in (
            self.ctx.test,
            self.home / "mission0.json",
            self.home / "assignment0.json",
            self.home / "plan0.json",
            self.receipt,
            self.ctx.directory / "journal.json",
        ):
            data = path.read_bytes()
            path.unlink()
            with self.subTest(path=path), self.assertRaises((OSError, ValueError)):
                self.check()
            path.write_bytes(data + b"x")
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.check()
            path.write_bytes(data)

    def test_require_closed_negative_result_and_complete_zero_inventory_even_if_rehashed(
        self,
    ):
        c = self.ctx
        counts = c.state["remaining"]
        original = c.state.copy()
        for update in (
            {"result": "unknown"},
            {"result": "passed"},
            {"phase": "hold"},
            {"cleanup_failure": "ValueError"},
            {"failure": None},
            {"state": {"guest": "PASS"}},
            {"state": {"guest": None}},
            {"state": {"guest_step": "unknown"}},
            {"state": {"guest_step": "inference", "guest_code": 91}},
            {"state": {"result_sha256": "0" * 64}},
            {"state": {"wire_sha256": "f" * 64}},
            {"state": {"output_sha256": "f" * 64}},
            {"state": {"pending": "gateway"}},
            *(
                {"state": {"remaining": counts | {"gateway": v}}}
                for v in (1, False, None, 0.0)
            ),
            {"state": {"remaining": {"live": 0}}},
            {"state": {"remaining": {}}},
        ):
            c.result, c.phase, c.cleanup_failure, c.failure = (
                "failed",
                "closed",
                None,
                "ValueError",
            )
            c.state = original.copy()
            for key, value in update.items():
                if key == "state":
                    c.state.update(value)
                else:
                    setattr(c, key, value)
            c.save()
            self.receipt.write_bytes(canonical(c.receipt()))
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.check()


class OCIFailureTests(Fixture):
    def stage(self, *, public=False, provision=setup_refused):
        self.board = object.__new__(drill.Drill)
        self.board.home = self.home
        self.config = dict(**SETTINGS["oci"], mode="guest-agent", output="json")
        if public:
            self.config["address"] = "ephemeral-ipv4"
        self.inputs = dict(
            reference=self.reference,
            expected_sha256=self.pin,
            plan=self.graph,
            stage_id=drill.STAGES[2],
            accepted=set(drill.STAGES[:2]),
            task=dict(id="T3", status="in_progress", role="tech-automations"),
            version="4.0.0",
        )
        mission = dict(stage=drill.STAGES[2], challenge="b" * 16, prior=restore())
        path = self.home / "mission2.json"
        path.write_bytes(canonical(mission))
        body = canonical(dict(output=mission["prior"])).decode()
        (self.home / "report1.json").write_bytes(canonical(dict(body=body)))
        assignment = workflow.prepare_assignment(
            **self.inputs, input_revision="sha256:" + checksum(mission)
        )
        plan, _ = providers.prepare("oci", self.config, path, 540, "T3", assignment)
        (self.home / "plan2.json").write_bytes(canonical(plan))
        (self.home / "assignment2.json").write_bytes(canonical(assignment))
        self.approved = checksum(plan)
        self.ctx = self.simulated_run(plan, provision=provision)

    def check(self):
        return self.board._failed_receipt(2, self.ctx.name, self.approved, self.inputs)

    def test_nat_refusal_requires_proof_before_launch(self):
        self.stage()
        self.assertEqual(self.check()["result"], "unknown")
        c = self.ctx
        original = c.state.copy()
        counts = original["remaining"].copy()
        del counts["nat"]
        for change in (
            dict(creating=False),
            dict(launch=True),
            dict(launch=False),
            dict(vm="vm"),
            dict(boot="boot"),
            dict(pending="nat"),
            dict(guest="FAIL"),
            dict(guest_step="download"),
            dict(result_sha256="a" * 64),
            dict(captures=[]),
            dict(output_sha256="b" * 64),
            dict(remaining=counts | {"gateway": 0}),
            dict(remaining=counts | {"nat": 1}),
        ):
            c.state = original | change
            c.save()
            (c.directory / "receipt.json").write_bytes(canonical(c.receipt()))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check()
        c.state = original
        c.failure = "TimeoutError"
        c.save()
        (c.directory / "receipt.json").write_bytes(canonical(c.receipt()))
        with self.assertRaises(ValueError):
            self.check()

    def test_public_guest_failure_needs_gateway_counter(self):
        self.stage(public=True, provision=None)
        self.assertEqual(self.check()["result"], "failed")
        c = self.ctx
        counts = c.state["remaining"].copy()
        counts["nat"] = counts.pop("gateway")
        c.save(remaining=counts)
        (c.directory / "receipt.json").write_bytes(canonical(c.receipt()))
        with self.assertRaises(ValueError):
            self.check()


@unittest.skipUnless(drill.bernstein is not None, "optional Bernstein and Org Kit")
class PrivateBoardTests(Fixture):
    def board(self):
        return drill.Drill(self.home, self.reference, self.pin)

    def init_board(self):
        board = self.board()
        with (
            patch.object(drill, "init_workspace", lambda *a, **kw: board.sdd.mkdir()),
            patch.object(drill, "compile_workflow", return_value=self.graph),
        ):
            return asyncio.run(board.init())

    def test_fail_once_on_temporary_board_and_check_replay(self):
        ids = self.init_board()
        reviewed = asyncio.run(self.board().plan(0, self.config))
        c = self.simulated_run(reviewed["plan"])
        args = [
            "guest_drill.py",
            "--home",
            str(self.home),
            "--reference",
            str(self.reference),
            "--sha256",
            self.pin,
            "fail",
            "aws-ec2",
            "--run",
            c.name,
            "--approved-plan",
            reviewed["approve"],
        ]
        with (
            patch.object(sys, "argv", args),
            patch.object(providers, "launch", side_effect=AssertionError("retry")),
        ):
            task = self.home / "task0.json"
            capture = drill.load(task)
            for change in (
                {"claimed_by_session": "other"},
                {"version": 0},
                {"claimed_at": 0},
            ):
                task.write_bytes(canonical(capture | change))
                with self.subTest(change=change), self.assertRaises(ValueError):
                    asyncio.run(drill.main())
                self.assertEqual(
                    self.board().task(0).status, drill.TaskStatus.IN_PROGRESS
                )
            task.write_bytes(canonical(capture))
            with (
                patch.object(drill, "verify_run_artifacts", return_value=[object()]),
                self.assertRaises(ValueError),
            ):
                asyncio.run(drill.main())
            result = asyncio.run(drill.main())
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["task_id"], ids[drill.STAGES[0]])
            self.assertEqual(result["receipt_sha256"], c.receipt()["receipt_sha256"])
            self.assertEqual(self.board().task(0).status, drill.TaskStatus.FAILED)
            self.assertEqual(
                self.board().task(1).status, drill.TaskStatus.BLOCKED_BY_FAILED_DEP
            )
            with self.assertRaises(ValueError):
                asyncio.run(drill.main())

    def plan_restore(self):
        self.init_board()

        def snapshot(c):
            # Controller-side serial fixture. No model, SQL execution or guest.
            image = b"SQLite format 3\0".ljust(8192, b"\0")
            output = dict(
                **drill.load(c.test),
                model=agent.MODEL,
                engine=agent.ENGINE,
                arch="x86_64",
                model_sha256=agent.ASSETS["model.gguf"][1],
                boot="f" * 24,
                inference="guest-cpu",
                count=22,
                digest=checksum(agent.inventory()),
                image_sha256=digest(image),
                snapshot=base64.b64encode(zlib.compress(image)).decode(),
                trace=[
                    dict(token="A", tool=tool, ms=1, prompt=digest(tool.encode()))
                    for tool in ("online_backup", "quick_check")
                ],
            )
            marker = island.marker(c)
            lines = frames(marker, canonical(output)) + [marker + " PASS"]
            island.observe(c, "\n".join(lines))

        first = asyncio.run(self.board().plan(0, self.config))
        c = self.simulated_run(first["plan"], snapshot)
        chain = self.board().record(0, c.name, first["approve"])
        asyncio.run(self.board().finish(0, chain["steps"][0]["report_sha256"]))
        self.config = dict(**SETTINGS["gcp-compute"], mode="guest-agent", output="json")
        return asyncio.run(self.board().plan(1, self.config))

    def test_gcp_failure_preserves_sealed_predecessor_after_launcher_change(self):
        second = self.plan_restore()
        c = self.simulated_run(second["plan"])
        report = self.home / "report0.json"
        original = report.read_bytes()
        report.write_bytes(original + b" ")
        with self.assertRaises(ValueError):
            asyncio.run(self.board().fail(1, c.name, second["approve"]))
        report.write_bytes(original)
        with patch.object(drill.provider_guest, "source", return_value=b"upgrade"):
            result = asyncio.run(self.board().fail(1, c.name, second["approve"]))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.board().task(0).status, drill.TaskStatus.DONE)
        self.assertEqual(self.board().task(1).status, drill.TaskStatus.FAILED)
        self.assertEqual(report.read_bytes(), original)

    def test_oci_setup_failure_closes_only_the_task_and_keeps_unknown_receipt(self):
        def restored(c):
            job = drill.load(c.test)
            output = restore(job["challenge"], checksum(job["prior"]))
            marker = island.marker(c)
            lines = frames(marker, canonical(output)) + [marker + " PASS"]
            island.observe(c, "\n".join(lines))

        second = self.plan_restore()
        c = self.simulated_run(second["plan"], restored)
        chain = self.board().record(1, c.name, second["approve"])
        asyncio.run(self.board().finish(1, chain["steps"][1]["report_sha256"]))
        self.config = dict(**SETTINGS["oci"], mode="guest-agent", output="json")
        third = asyncio.run(self.board().plan(2, self.config))
        c = self.simulated_run(third["plan"], provision=setup_refused)
        receipt = c.directory / "receipt.json"
        original = receipt.read_bytes()
        self.assertEqual(drill.load(receipt)["result"], "unknown")
        with patch.object(providers, "launch", side_effect=AssertionError("retry")):
            result = asyncio.run(self.board().fail(2, c.name, third["approve"]))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.board().task(2).terminal_reason, "oci_setup_failed")
        self.assertEqual(receipt.read_bytes(), original)
        self.assertFalse((self.home / "report2.json").exists())
