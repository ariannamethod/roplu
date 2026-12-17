"""Check the exact Compose container and its lifecycle, including a failing test."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from roplu.provisioning.drivers import defang as adapter
from roplu import providers
from roplu.provisioning import profiles
from roplu.provisioning.core import Context, digest
from roplu.evidence.records import canonical


class ComposeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.script = self.root / "job.cjs"
        self.script.write_text("require('node:assert/strict').equal(1,2)")
        self.cfg = {"runtime": "compose-local"}
        self.ctx = Context(
            "defang",
            "roplu-" + "a" * 16,
            self.cfg,
            self.root,
            self.script,
            30,
            plan=profiles.resolve("defang", self.cfg),
        )
        self.ctx.state.update(creating=True, daemon="local", cid="2" * 64)

    def test_offline_and_scoped(self):
        service = adapter._service(self.ctx)
        self.assertEqual(service["network_mode"], "none")
        self.assertEqual(service["restart"], "no")
        self.assertEqual(service["labels"]["roplu.job"], self.ctx.name)
        self.assertNotIn("volumes", service)
        self.assertNotIn("ports", service)
        with self.assertRaises(ValueError):
            providers.prepare("defang", {"runtime": "cloud"}, self.script, 30, "key")

    def test_name_reuse_and_uncertain_create_never_remove_another_job(self):
        engine = Mock(daemon_id="local")
        with patch.object(adapter, "Docker", return_value=engine):
            for cid in ("", "3" * 64):
                engine.command.return_value = cid
                with self.assertRaises(ValueError):
                    adapter.remove(self.ctx)
            self.assertTrue(
                all(c.args[0] == "ps" for c in engine.command.call_args_list)
            )
            engine.daemon_id = "other"
            with self.assertRaises(ValueError):
                adapter.remove(self.ctx)

    def test_changed_labels_prevent_removal(self):
        engine = Mock(daemon_id="local")
        engine.command.side_effect = [
            self.ctx.state["cid"],
            '["/' + self.ctx.name + '","' + adapter.IMAGE + '",{},{}]',
        ]
        with (
            patch.object(adapter, "Docker", return_value=engine),
            self.assertRaises(ValueError),
        ):
            adapter.remove(self.ctx)
        self.assertEqual(
            [c.args[0] for c in engine.command.call_args_list], ["ps", "inspect"]
        )

    @unittest.skipUnless(
        os.getenv("ROPLU_DOCKER") == "1", "needs local Docker and Compose"
    )
    def test_live_failure_releases_container_and_cannot_rerun(self):
        plan, data = providers.prepare("defang", self.cfg, self.script, 30, "failure")
        args = (self.root / "runs", plan, self.cfg, data, digest(canonical(plan)))
        first = providers.launch(*args)
        self.assertEqual((first.phase, first.result), ("closed", "failed"))
        self.assertTrue(first.state["absent"])
        self.assertEqual(providers.launch(*args).receipt(), first.receipt())
