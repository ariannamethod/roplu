"""Exercise the operator boundary without a provider account."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock
from roplu import platforms, providers
from roplu.provisioning import core as provider_core
from roplu.provisioning.drivers import local as provider_local, edge as provider_edge
from roplu.evidence import records
from roplu.provisioning.core import digest, Context


class ProviderTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = root / "private"
        self.test = root / "original.cjs"
        self.test.write_bytes(b"const text='test'\r\n")
        self.plan, self.data = providers.prepare("local", {}, self.test, 35, "task-3")
        self.approve = digest(records.canonical(self.plan))
        self.mod = Mock()

    def start(self):
        with patch.object(providers, "driver", return_value=self.mod):
            return providers.launch(self.home, self.plan, {}, self.data, self.approve)

    def test_catalog_does_not_treat_inventory_as_admission(self):
        rows = providers.catalog()
        self.assertEqual([r["platform"] for r in rows], list(platforms.CATALOG))
        self.assertEqual(len(rows), 33)
        self.assertTrue(all(row["modes"] and row["evidence"] for row in rows))
        self.assertEqual(
            {r["platform"] for r in rows if r["evidence"] == "live-isolated-python"},
            set(providers.ISLAND),
        )
        self.assertEqual(
            {r["platform"] for r in rows if r["local_only"]},
            {"local", "prefect", "netlify", "cf-pages", "defang"},
        )
        netlify = next(row for row in rows if row["platform"] == "netlify")
        self.assertEqual(netlify["evidence"], "local-esbuild-node")
        self.assertEqual(netlify["modes"], ["local"])
        for platform in ("replit", "defang"):
            with self.assertRaises(ValueError):
                providers.prepare(platform, {}, self.test, 35, "test")
        self.assertFalse(self.home.exists())

    def test_drift_and_missing_approval_prevent_any_dispatch(self):
        for data, cfg, approved in (
            (b"other", {}, self.approve),
            (self.data, {"other": 1}, self.approve),
            (self.data, {}, "wrong"),
        ):
            with self.assertRaises(ValueError):
                providers.launch(self.home, self.plan, cfg, data, approved)
        self.assertFalse(self.home.exists())
        with self.assertRaises(ValueError):
            providers.prepare(
                "local", {"password": "placeholder"}, self.test, 30, "task"
            )

    def test_local_rehearsal_cannot_be_presented_as_hosted(self):
        test = self.test
        local, raw = providers.prepare(
            "cf-workers", {"runtime": "local"}, test, 35, "t1"
        )
        hosted, _ = providers.prepare(
            "cf-workers", {"runtime": "workflow", "account": "1" * 32}, test, 35, "t1"
        )
        self.assertEqual(local["execution"], {"scope": "local", "profile": "local"})
        self.assertEqual(
            hosted["execution"], {"scope": "provider", "profile": "workflow"}
        )
        drift = local | {"execution": hosted["execution"]}
        with self.assertRaises(ValueError):
            providers.launch(
                self.home,
                drift,
                {"runtime": "local"},
                raw,
                digest(records.canonical(drift)),
            )
        receipt = self.start().receipt()
        self.assertEqual(receipt["execution"], {"scope": "local", "profile": "docker"})

    def test_attempt_is_never_reissued(self):
        first = self.start()
        again = self.start()
        self.assertEqual(first.receipt(), again.receipt())
        self.mod.execute.assert_called_once()
        self.mod.remove.assert_called_once()
        changed = self.plan | {"timeout": 61}
        with self.assertRaises(ValueError):
            providers.launch(
                self.home, changed, {}, self.data, digest(records.canonical(changed))
            )

    def test_lost_create_reply_never_dispatches_again(self):
        self.mod.provision.side_effect = TimeoutError
        ctx = self.start()
        self.assertEqual(ctx.result, "unknown")
        self.assertEqual(self.start().name, ctx.name)
        self.mod.provision.assert_called_once()
        self.mod.remove.assert_called_once()
        self.mod.execute.assert_not_called()

    def test_provision_cannot_replace_test(self):
        self.mod.provision.side_effect = lambda c: c.test.write_bytes(b"other")
        ctx = self.start()
        self.assertEqual(ctx.result, "unknown")
        self.mod.execute.assert_not_called()
        self.mod.remove.assert_called_once()

    def test_interrupted_dispatch_cleans_up(self):
        self.mod.execute.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.start()
        self.mod.remove.assert_called_once()
        self.assertEqual(self.start().result, "unknown")

    def test_lost_cleanup_remains_held_until_confirmed(self):
        self.mod.remove.side_effect = [TimeoutError(), None]
        with self.assertRaises(TimeoutError):
            self.start()
        ctx = self.start()
        self.assertEqual((ctx.phase, ctx.result), ("hold", "passed"))
        self.assertFalse(provider_core.verify_receipt(ctx.receipt(), ctx.receipt()))
        with patch.object(providers, "driver", return_value=self.mod):
            closed = providers.cleanup(self.home, ctx.name)
            self.assertEqual(
                closed.receipt(), providers.cleanup(self.home, ctx.name).receipt()
            )
        self.assertEqual(self.mod.remove.call_count, 2)
        self.mod.execute.assert_called_once()
        self.assertTrue(
            provider_core.verify_receipt(closed.receipt(), closed.receipt())
        )
        self.assertFalse(provider_core.verify_receipt(ctx.receipt(), closed.receipt()))

    def test_closed_journal_recovers_missing_receipt_without_running_again(self):
        ctx = self.start()
        file = ctx.directory / "receipt.json"
        value = file.read_bytes()
        file.unlink()
        providers.cleanup(self.home, ctx.name)
        self.assertEqual(file.read_bytes(), value)
        file.unlink()
        self.start()
        self.assertEqual(file.read_bytes(), value)
        file.write_text("{}")
        with self.assertRaises(ValueError):
            self.start()
        self.mod.execute.assert_called_once()

    def test_corruption_blocks_removal(self):
        ctx = self.start()
        path = ctx.directory / "journal.json"
        info = json.loads(path.read_bytes())
        info["body"]["state"]["id"] = "other"
        path.write_text(json.dumps(info))
        with self.assertRaises(ValueError):
            providers.cleanup(self.home, ctx.name)

    def test_executes_exact_reviewed_crlf_bytes(self):
        ctx = self.start()
        with (
            patch.object(provider_local, "Docker") as factory,
            patch.object(provider_local, "Database"),
            patch.object(provider_local.runner, "submit") as run,
        ):
            ctx.state.update(daemon="fixture", attempt="a" * 32)
            factory.return_value.daemon_id = "fixture"
            run.return_value = dict(outcome="SUCCEEDED", phase="RELEASED")
            provider_local._run(ctx)
            self.assertEqual(
                json.loads(run.call_args.args[5])["job.test.cjs"].encode(), self.data
            )

    def test_no_cleanup_if_local_attempt_missing_after_dispatch(self):
        from roplu.state.db import Database

        ctx = self.start()
        Database(ctx.directory / "worker")
        ctx.save(attempt="b" * 32)
        with self.assertRaises(ValueError):
            provider_local.remove(ctx)

    def test_reference_hash_binds_task_and_file_before_provisioning(self):
        for mismatch in (
            dict(task_id="T2"),
            dict(input_revision="sha256:" + "a" * 64),
            dict(mode="execute"),
        ):
            valid = dict(
                schema="roplu.assignment.v1",
                task_id="T1",
                input_revision="sha256:" + digest(self.data),
                mode="reference-only",
            )
            with self.assertRaises(ValueError):
                providers.prepare("local", {}, self.test, 35, "T1", valid | mismatch)

    def test_worker_workflow_is_scoped_and_never_uses_public_routes(self):
        ctx = Context(
            "cf-workers",
            "roplu-" + "a" * 16,
            {"runtime": "workflow", "account": "1" * 32},
            self.test.parent,
            self.test,
            30,
        )
        script, flow, instance = provider_edge._remote(ctx)
        log = []
        objects = {}

        def provider(c, method, path, body=None, **options):
            self.assertIn(ctx.name, path)
            log.append((method, path))
            if method == "PUT" and path == script:
                objects[script + "/settings"] = {"tags": [ctx.name]}
                objects[script + "/subdomain"] = {
                    "enabled": False,
                    "previews_enabled": False,
                }
            elif method == "PUT":
                objects[path] = body
            elif method == "POST":
                objects[instance] = {"status": "complete", "output": ctx.name}
                return body
            elif method == "DELETE":
                del objects[script + "/settings" if path == script else path]
            return objects.get(path)

        with patch.object(provider_edge, "_request", side_effect=provider):
            provider_edge.validate(ctx)
            provider_edge.provision(ctx)
            provider_edge.execute(ctx)
            provider_edge.remove(ctx)
            provider_edge.remove(ctx)
        self.assertEqual([p for m, p in log if m == "DELETE"], [instance, flow, script])
        self.assertEqual([p for m, p in log if m == "POST"], [flow + "/instances"])
        self.assertNotIn(("POST", script + "/subdomain"), log)

    @unittest.skipUnless(
        os.environ.get("ROPLU_TEST_WORKER_RUNTIME") == "1",
        "local edge dependencies required",
    )
    def test_local_workerd_and_netlify_style_handler(self):
        src = Path(__file__).resolve().parents[1] / "examples/providers/check-slot.js"
        for key in ("cf-pages", "cf-workers", "netlify"):
            cfg = {"runtime": "local"}
            plan, raw = providers.prepare(key, cfg, src, 45, "edge")
            ctx = providers.launch(
                self.home, plan, cfg, raw, digest(records.canonical(plan))
            )
            self.assertEqual(ctx.result, "passed")
            self.assertFalse((ctx.directory / "edge").exists())

    @unittest.skipUnless(
        os.environ.get("ROPLU_TEST_WORKER_RUNTIME") == "1",
        "local edge dependencies required",
    )
    def test_netlify_executes_bundle_and_cleans_up_after_failure(self):
        cfg = {"runtime": "local"}
        cases = [
            (
                "module",
                "function check(run) { return import.meta.url.endsWith('/out/test.mjs') ? run : null }",
                "passed",
            ),
            ("mismatch", "function check() { return 'wrong' }", "unknown"),
            ("syntax", "function check(", "unknown"),
        ]
        for key, source, expected in cases:
            with self.subTest(key=key):
                self.test.write_text(source)
                plan, raw = providers.prepare("netlify", cfg, self.test, 45, key)
                ctx = providers.launch(
                    self.home, plan, cfg, raw, digest(records.canonical(plan))
                )
                self.assertEqual(ctx.result, expected)
                self.assertEqual(
                    ctx.receipt()["execution"], {"scope": "local", "profile": "local"}
                )
                self.assertFalse((ctx.directory / "edge").exists())
