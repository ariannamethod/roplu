"""Offline serial console frames and retained JSON in provider workflow evidence."""

import base64
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu.provisioning.drivers import island as island
from roplu.provisioning import output as output
from roplu.provisioning import workflow as provider_workflow
from roplu import providers
from roplu.integrations import workflow
from roplu.provisioning.core import Context, digest, verify_receipt
from roplu.evidence.records import canonical
from test_provider_workflow import projection

RUN = "roplu-" + "a" * 16
SETTINGS = {
    "aws-ec2": dict(
        account="123456789012", region="us-east-1", image="ami-" + "1" * 17
    ),
    "gcp-compute": dict(
        project="test-project", zone="us-west1-a", image="debian-13-trixie-v20260601"
    ),
    "oci": dict(
        tenancy="ocid1.tenancy.oc1..example",
        region="us-ashburn-1",
        image="Canonical-Ubuntu-24.04-2026.01.01",
    ),
}


def frames(marker, data):
    """Model GNU base64 -w 96 and the serial sender's one-based chunk numbers."""
    raw = base64.b64encode(data).decode("ascii")
    checksum = digest(data)
    return [
        f"{marker} DATA {checksum} {i // 96 + 1} {raw[i : i + 96]}"
        for i in range(0, len(raw), 96)
    ] + [f"{marker} END {checksum} {len(data)}"]


class ProviderOutputTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(Context, "command", side_effect=AssertionError("no CLI"))
        )
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.inputs = projection(root / "reference.json")
        self.directory = root / RUN
        self.directory.mkdir()
        self.job = self.directory / "job.py"
        self.job.write_bytes(b"""print('{"ok":true}')\n""")
        self.assignment = workflow.prepare_assignment(
            **self.inputs, input_revision="sha256:" + digest(self.job.read_bytes())
        )
        self.path = self.directory / "output.json"
        self.ctx = self.context()
        self.marker = island.marker(self.ctx)
        self.ok = self.marker + " PASS"

    def context(self, *, export=True):
        config = dict(mode="isolated-python", **SETTINGS["aws-ec2"])
        if export:
            config["output"] = "json"
        plan, _ = providers.prepare(
            "aws-ec2", config, self.job, 180, "T1", self.assignment
        )
        return Context(
            "aws-ec2",
            RUN,
            config,
            self.directory,
            self.job,
            180,
            plan=plan,
            phase="executing",
        )

    def finish(self, ctx):
        ctx.phase, ctx.result = "closed", "passed"
        ctx.save()
        (ctx.directory / "receipt.json").write_bytes(canonical(ctx.receipt()))

    def report(self, ctx):
        return provider_workflow.report(
            ctx.directory,
            **self.inputs,
            assignment=self.assignment,
            expected_run=ctx.name,
            reviewed_plan_sha256=digest(canonical(ctx.plan)),
        )

    def observe(self, data):
        return island.observe(
            self.ctx, "\n".join([*frames(self.marker, data), self.ok])
        )

    def assert_no_output(self):
        self.assertFalse(self.path.exists())
        self.assertNotIn("output_sha256", self.ctx.state)
        self.assertNotIn("wire_sha256", self.ctx.state)
        self.assertNotIn("output_sha256", self.ctx.receipt())

    def test_opt_in_is_visible_before_dispatch_and_stderr_stays_private(self):
        self.assertEqual(self.ctx.plan["output"], "provider-visible-json")
        script = island.script(self.ctx).decode()
        self.assertIn(output.emit(self.marker), script)
        self.assertIn("for copy in 1 2", script)
        self.assertIn("base64 -w 96 output", script)
        self.assertIn(">output 2>/dev/null", script)
        self.assertNotIn("output_sha256", self.ctx.receipt())
        for bad in ("text", None, True, {}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                providers.prepare(
                    "aws-ec2", self.ctx.config | {"output": bad}, self.job, 180, "T1"
                )

    def test_launch_requires_matching_visibility_even_with_a_fresh_pin(self):
        home = self.directory / "unused"
        hidden = self.ctx.plan.copy()
        del hidden["output"]
        for plan in (hidden, self.ctx.plan | {"kind": "node"}):
            with self.subTest(plan=plan), self.assertRaisesRegex(ValueError, "review"):
                providers.launch(
                    home,
                    plan,
                    self.ctx.config,
                    self.job.read_bytes(),
                    digest(canonical(plan)),
                )
            self.assertFalse(home.exists())

    def test_replaying_closed_run_needs_original_output_without_new_dispatch(self):
        home = self.directory.parent
        key = digest(
            canonical({"platform": self.ctx.platform, "key": self.ctx.plan["key"]})
        )
        (home / (key + ".run")).write_text(RUN)
        self.assertTrue(self.observe(b'{"n":1}'))
        self.finish(self.ctx)
        self.path.unlink()
        with self.assertRaises((OSError, ValueError)):
            providers.launch(
                home,
                self.ctx.plan,
                self.ctx.config,
                self.job.read_bytes(),
                digest(canonical(self.ctx.plan)),
            )
        self.assertEqual(Context.read(self.directory).phase, "closed")

    def test_script_metadata_fits_each_provider_at_source_cap(self):
        for platform, fields in SETTINGS.items():
            for export in (False, True):
                with self.subTest(platform=platform, export=export):
                    config = dict(mode="isolated-python", **fields)
                    if export:
                        config["output"] = "json"
                    self.job.write_bytes(b"#" * 9000)
                    plan, _ = providers.prepare(platform, config, self.job, 180, "T1")
                    ctx = Context(
                        platform, RUN, config, self.directory, self.job, 180, plan=plan
                    )
                    script = island.script(ctx)
                    if platform == "oci":
                        self.assertTrue(script.startswith(b"#cloud-boothook\n"))
                        metadata = {
                            "user_data": base64.b64encode(script).decode("ascii")
                        }
                        self.assertLessEqual(len(canonical(metadata)), 32 * 1024)
                    else:
                        self.assertLessEqual(
                            len(script), (16 if platform == "aws-ec2" else 256) * 1024
                        )
                    self.job.write_bytes(b"#" * 9001)
                    with self.assertRaises(ValueError):
                        providers.prepare(platform, config, self.job, 180, "T1")

    def test_duplicate_reordered_frames_reassemble_exact_limit(self):
        value = {"v": "x" * (output.LIMIT - len(canonical({"v": ""})))}
        data = canonical(value)
        self.assertEqual(len(data), 2048)
        lines = frames(self.marker, data)
        console = "\r\n".join(
            "[serial] " + s for s in [*reversed(lines), *lines, self.ok, self.ok]
        )
        self.assertTrue(island.observe(self.ctx, console))
        self.assertTrue(island.observe(self.ctx, console))
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        self.assertEqual(output.verified(self.ctx), value)

    def test_wrong_run_or_input_cannot_supply_frames_or_pass(self):
        for foreign in (
            self.marker.replace(RUN, "roplu-" + "b" * 16),
            self.marker.replace(digest(self.job.read_bytes()), "0" * 64),
        ):
            for data_marker, status_marker in (
                (foreign, self.marker),
                (self.marker, foreign),
            ):
                with self.subTest(data=data_marker, status=status_marker):
                    lines = frames(data_marker, b'{"n":1}') + [status_marker + " PASS"]
                    self.assertFalse(island.observe(self.ctx, "\n".join(lines)))
                    self.assert_no_output()

    def test_missing_fragments_never_publish_even_with_pass(self):
        lines = frames(self.marker, canonical({"text": "x" * 170}))
        for index in range(len(lines)):
            incomplete = lines[:index] + lines[index + 1 :] + [self.ok]
            with self.subTest(index=index):
                self.assertFalse(island.observe(self.ctx, "\n".join(incomplete)))
                self.assert_no_output()
        self.assertTrue(island.observe(self.ctx, "\n".join([*lines, self.ok])))

    def test_malformed_offsets_duplicates_and_checksum_changes_are_rejected(self):
        data = b'{"value":2}'
        part, end = frames(self.marker, data)
        wrong = part.replace(digest(data), "0" * 64)
        prefix = part.rsplit(" ", 2)[0]
        for label, lines in {
            "conflicting bytes": [part, part.rsplit(" ", 1)[0] + " AAAA", end],
            "conflicting checksum": [wrong, end],
            "false checksum": [wrong, end.replace(digest(data), "0" * 64)],
            "conflicting sizes": [part, end, end.rsplit(" ", 1)[0] + " 1"],
            "invalid base64": [prefix + " 1 AAA", end],
            "size mismatch": [part, end.rsplit(" ", 1)[0] + " 1"],
            "end payload": [part, end + " AAAA"],
            "missing data": [prefix + " 1", end],
            "zero index": [prefix + " 0 AAAA", end],
            "large index": [prefix + " 30 AAAA", end],
            "unexpected index": [prefix + " 2 AAAA", end],
            "too large": [part, end.rsplit(" ", 1)[0] + " 2049"],
        }.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                island.observe(self.ctx, "\n".join([*lines, self.ok]))
            self.assert_no_output()

    def test_unsafe_or_ambiguous_json_cannot_be_published(self):
        for bad in (
            b"{}",
            b"null",
            b"true",
            b'[{"v":1}]',
            b'{"a":2}{"a":3}',
            b'{"n":1,"n":2}',
            b'{"a":{"k":1,"k":2}}',
            b'{"x":"\\ud800"}',
            b'{"q":"\xff"}',
            b'{"n":NaN}',
            b'{"n":Infinity}',
            b'{"n":1e999}',
            b'{"n":[' + b"1e-5," * 380 + b"0]}",
        ):
            with self.subTest(raw=bad[:25]), self.assertRaises(ValueError):
                self.observe(bad)
            self.assert_no_output()

    def test_failed_guest_cannot_publish_output(self):
        lines = frames(self.marker, b'{"ok":true}') + [self.marker + " FAIL"]
        with self.assertRaises(ValueError):
            island.observe(self.ctx, "\n".join(lines))
        self.assertEqual(self.ctx.result, "failed")
        self.assert_no_output()

    def test_verified_report_binds_canonical_bytes_and_keeps_approval_separate(self):
        raw = ' { "note": "Δ", "approved":true, "a": {"index": 2} }\n'.encode()
        self.assertTrue(self.observe(raw))
        value = json.loads(raw)
        self.assertEqual(self.path.read_bytes(), canonical(value))
        self.assertEqual(self.ctx.state["wire_sha256"], digest(raw))
        self.finish(self.ctx)
        receipt = self.ctx.receipt()
        self.assertEqual(receipt["output_sha256"], digest(canonical(value)))
        self.assertFalse(verify_receipt(receipt | {"output_sha256": "0" * 64}, receipt))
        envelope = self.report(self.ctx)
        body = json.loads(envelope["content"]["body"])
        self.assertEqual(body["output"], value)
        self.assertEqual(body["receipt"], receipt)
        self.assertIs(body["approved"], False)
        self.assertIs(envelope["approved"], False)
        self.assertEqual(
            envelope["content_hash"], "sha256:" + digest(canonical(envelope["content"]))
        )

    def test_output_drift_blocks_artifact_export(self):
        self.assertTrue(self.observe(b'{"a":1}'))
        self.finish(self.ctx)
        self.report(self.ctx)
        for changed in (b'{"a":2}', b'{"a":1}\n', None):
            if changed is None:
                self.path.unlink()
            else:
                self.path.write_bytes(changed)
            with self.subTest(data=changed), self.assertRaises(ValueError):
                self.report(self.ctx)

    def test_json_mode_needs_a_retained_digest_even_for_matching_receipts(self):
        self.path.write_bytes(b'{"value":2}')
        self.finish(self.ctx)
        self.assertNotIn("output_sha256", self.ctx.receipt())
        with self.assertRaises(ValueError):
            self.report(self.ctx)

    def test_existing_output_is_never_replaced(self):
        self.path.write_bytes(b'{"a":0}')
        with self.assertRaises(ValueError):
            self.observe(b'{"a":1}')
        self.assertEqual(self.path.read_bytes(), b'{"a":0}')
        self.path.unlink()
        self.path.symlink_to(self.job)
        with self.assertRaises(ValueError):
            self.observe(b'{"a":1}')
        self.assertTrue(self.path.is_symlink())

    def test_legacy_jobs_ignore_unsolicited_frames_and_files(self):
        ctx = self.context(export=False)
        self.assertNotIn("output", ctx.plan)
        script = island.script(ctx)
        self.assertNotIn(b" DATA ", script)
        self.assertNotIn(b" END ", script)
        self.assertNotIn(b">output", script)
        lines = frames(self.marker, b'{"a":1}') + [self.ok]
        self.assertTrue(island.observe(ctx, "\n".join(lines)))
        self.assertFalse(self.path.exists())
        self.path.write_bytes(b'{"a":1}')
        self.finish(ctx)
        self.assertNotIn("output_sha256", ctx.receipt())
        with self.assertRaises(ValueError):
            output.verified(ctx)
        self.assertNotIn("output", json.loads(self.report(ctx)["content"]["body"]))
