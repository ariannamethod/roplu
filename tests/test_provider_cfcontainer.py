"""Offline checks and an optional loopback workerd exercise with a simulated container."""

import json
import os
from pathlib import Path
import re
import secrets
import selectors
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from roplu.provisioning.drivers import cfcontainer as cf
from roplu.state.config import IMAGE
from roplu.provisioning.core import Context, digest

DIR = Path(__file__).resolve().parents[1] / "deployment/provider-cfcontainer"
SOURCE = b"require('node:test')('ok',()=>{});"


class ContainerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        key = secrets.token_bytes(32)
        env = patch.dict(os.environ, {cf._KEY: key.hex()})
        env.start()
        self.addCleanup(env.stop)
        root = Path(folder.name)
        test = root / "job.test.cjs"
        test.write_bytes(SOURCE)
        cfg = dict(
            port=8787,
            private_binding=True,
            key_sha256=digest(key),
            approved_sha256=digest(SOURCE),
        )
        self.ctx = Context(
            "cf-containers",
            "roplu-" + "0" * 16,
            cfg,
            root,
            test,
            30,
            plan=dict(test_sha256=digest(SOURCE)),
        )

    def test_closed_by_default(self):
        ctx = self.ctx
        cf.validate(ctx)
        for key, bad in [
            ("port", 80),
            ("private_binding", False),
            ("approved_sha256", "0" * 64),
        ]:
            with patch.dict(ctx.config, {key: bad}), self.assertRaises(ValueError):
                cf.validate(ctx)
        with patch.dict(os.environ, {cf._KEY: ""}), self.assertRaises(ValueError):
            cf.provision(ctx)
        self.assertFalse(ctx.state)
        cfg = json.loads((DIR / "wrangler.example.jsonc").read_bytes())
        self.assertFalse(cfg["workers_dev"] or cfg["preview_urls"] or cfg["routes"])
        self.assertEqual(cfg["containers"][0]["scheduling_policy"], "durable_object")
        self.assertIn(IMAGE, (DIR / "Dockerfile").read_text())

    def test_bad_signature_and_replay_kept_unconfirmed(self):
        old = []
        ctx = self.ctx
        with patch.object(cf.http.client, "HTTPConnection") as http:
            channel = http.return_value
            reply = channel.getresponse.return_value
            reply.status = 200

            def response(*args):
                raw = channel.request.call_args.args[2]
                doc = json.loads(raw)
                doc.pop("source")
                if not old:
                    old.append(
                        json.dumps(
                            dict(doc, phase="ready", running=True, inspected=True)
                        ).encode()
                    )
                return old[0]

            reply.read.side_effect = response
            reply.getheader.side_effect = lambda *_: cf._sign(
                cf._key(ctx), b"reply", response()
            )
            cf.provision(ctx)
            with self.assertRaises(ValueError):
                cf.execute(ctx)
            reply.getheader.side_effect = lambda *_: "0" * 64
            with self.assertRaises(ValueError):
                cf.remove(ctx)
            self.assertNotIn("container_removed", ctx.state)

    def test_loss_after_destroy_needs_a_fresh_observation(self):
        ctx = self.ctx
        with patch.object(
            cf,
            "_call",
            side_effect=[
                {"phase": "ready"},
                {"phase": "finished", "exit": 0},
                {"phase": "closed"},
                ValueError(),
                {"phase": "closed"},
                {"phase": "closed", "running": False, "inspected": True},
            ],
        ) as call:
            cf.provision(ctx)
            cf.execute(ctx)
            with self.assertRaises(ValueError):
                cf.execute(ctx)
            with self.assertRaises(ValueError):
                cf.remove(ctx)
            self.assertNotIn("container_removed", ctx.state)
            cf.remove(ctx)
            cf.remove(ctx)
            self.assertTrue(ctx.state["container_removed"])
            self.assertEqual(
                [x.args[1] for x in call.call_args_list],
                ["start", "execute", "remove", "status", "remove", "status"],
            )

    @unittest.skipUnless(shutil.which("node"), "Node 24+ required")
    def test_actual_node_launcher(self):
        script = re.search(
            r"const runner = String.raw`(.*?)`;", (DIR / "worker.ts").read_text(), re.S
        )[1]
        node = shutil.which("node")
        if (
            int(
                subprocess.check_output(
                    [node, "-p", "process.versions.node.split('.')[0]"]
                )
            )
            < 24
        ):
            self.skipTest("Node 24+ required")
        for data, code in [(SOURCE, 0), (b"throw Error('example');", 1)]:
            result = subprocess.run(
                [node, "-e", script, "5000"],
                input=data,
                timeout=10,
                capture_output=True,
            )
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertEqual(result.stdout, b"")

    @unittest.skipUnless(
        os.environ.get("ROPLU_TEST_WORKER_RUNTIME") == "1",
        "requires sibling provider-edge dependencies",
    )
    def test_real_worker_with_simulated_container(self):
        ctx = self.ctx
        with subprocess.Popen(
            ["node", str(DIR / "local-check.mjs"), ctx.config["approved_sha256"]],
            stdout=subprocess.PIPE,
            stdin=subprocess.PIPE,
        ) as proc:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    self.assertTrue(selector.select(10))
                    ctx.config["port"] = int(proc.stdout.readline())
                cf.provision(ctx)
                saved = ctx.state["container_claim"]
                with (
                    patch.dict(ctx.state, {"container_claim": "f" * 32}),
                    self.assertRaises(ValueError),
                ):
                    cf.remove(ctx)
                self.assertEqual(ctx.state["container_claim"], saved)
                cf.execute(ctx)
                self.assertEqual(ctx.state["container_exit"], 0)
                with self.assertRaises(ValueError):
                    cf._call(ctx, "execute")
                cf.remove(ctx)
                self.assertTrue(ctx.state["container_removed"])
                with self.assertRaises(ValueError):
                    cf._call(ctx, "start")
                self.assertEqual(cf._call(ctx, "status")["phase"], "closed")
                # Exercise the external operator path, single-use key and receipt readback.
                settings = ctx.directory / "config.json"
                settings.write_text(json.dumps(ctx.config))
                common = [
                    "--config",
                    str(settings),
                    "--test",
                    str(ctx.test),
                    "--timeout",
                    "30",
                ]

                def cli(*args):
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "roplu.providers",
                            "--home",
                            str(ctx.directory / "home"),
                            *args,
                        ],
                        capture_output=True,
                        timeout=15,
                        check=True,
                    )
                    return json.loads(result.stdout)

                plan = cli("plan", "cf-containers", *common)
                command = [
                    "run",
                    "cf-containers",
                    *common,
                    "--approve",
                    plan["approve"],
                ]
                report = cli(*command)
                self.assertEqual(report["result"], "passed")
                self.assertEqual(report["cleanup"], "confirmed")
                self.assertEqual(report, cli(*command))
                self.assertEqual(report, cli("cleanup", report["run"]))
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        self.assertEqual(proc.returncode, 0)
