"""Private repository simulator. No GitHub request or metered runner is used."""

import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from roplu.provisioning.drivers import github as gh
from roplu.provisioning.core import Context

WORKFLOW = (
    Path(__file__).resolve().parents[1] / "deployment/provider-github/roplu-test.yml"
).read_bytes()
SOURCE = b"require('node:test')('addition',()=>require('node:assert').equal(1+1,2));"
CONTAINER = b'{"name":"dedicated"}'
RUN = "roplu-" + "a" * 16
SHA = "b" * 40


class Repo:
    def __init__(self, ctx):
        self.ctx = ctx
        self.posts = []
        self.private = True
        self.mutable = False
        self.lost = False
        self.active = False
        self.foreign = False
        self.deleted = 0
        self.step = "success"
        self.workflow = WORKFLOW
        self.received = None

    def command(self, argv, stdin=None, **kw):
        if argv[0] == "ssh-keygen":
            return ""
        if argv[:3] == ["gh", "codespace", "ssh"]:
            assert self.active
            self.received = stdin
            return json.dumps(dict(run=RUN, digest=sha256(SOURCE).hexdigest()))
        assert argv[:4] == ["gh", "api", "--hostname", "github.com"]
        method, path = argv[7:9]
        if method == "POST":
            self.posts.append(path)
            if path.endswith("/cancel"):
                self.active = False
                return "{}"
            self.active = True
            if self.lost:
                raise ValueError("lost")
            if path.endswith("/dispatches"):
                assert SOURCE not in stdin and json.loads(stdin)["ref"] == "checked"
                self.active = False
                return '{"workflow_run_id":3}'
            assert path.endswith("/codespaces")
            assert json.loads(stdin)["ref"] == "refs/tags/checked"
            return '{"id":4,"name":"exact-worker"}'
        if method == "DELETE":
            assert path == "user/codespaces/exact-worker"
            self.deleted += 1
            self.active = False
            return ""
        return json.dumps(self.fetch(path))

    def fetch(self, path):
        if path == "user":
            return dict(id=1)
        if path == "repos/owner/project":
            return dict(private=self.private, id=2, full_name="owner/project")
        if path.endswith("releases/tags/checked"):
            return dict(immutable=not self.mutable, draft=False, tag_name="checked")
        if "git/matching-refs/" in path:
            return []
        if path.endswith("git/ref/tags/checked"):
            return dict(ref="refs/tags/checked", object=dict(type="commit", sha=SHA))
        if "/contents/" in path:
            assert path.endswith("?ref=" + SHA)
            name = path.split("/contents/")[1].split("?")[0]
            raw = {
                gh.FILE: self.workflow,
                "roplu.test.cjs": SOURCE,
                gh.DEVCONTAINER: CONTAINER,
            }[name]
            return dict(
                type="file",
                path=name,
                content=base64.b64encode(raw).decode(),
                encoding="base64",
            )
        if path.endswith("/" + gh.WORKFLOW):
            return dict(state="active", path=gh.FILE, id=5)
        if path.endswith("codespaces?per_page=100"):
            rows = (
                [
                    dict(
                        owner=dict(id=1),
                        repository=dict(id=2),
                        name="exact-worker",
                        id=44 if self.foreign else 4,
                        display_name=RUN,
                        state="Available",
                    )
                ]
                if self.active
                else []
            )
            return dict(total_count=len(rows), codespaces=rows)
        if path.endswith("attempts/1/jobs"):
            return dict(
                total_count=1,
                jobs=[
                    dict(
                        id=6,
                        run_id=3,
                        status="completed",
                        conclusion="success",
                        steps=[
                            dict(name="Run reviewed Roplu test", conclusion=self.step)
                        ],
                    )
                ],
            )
        if path.endswith("/runs/3"):
            return dict(
                id=3,
                display_title=gh._title(self.ctx),
                workflow_id=5,
                run_attempt=1,
                event="workflow_dispatch",
                head_sha="0" * 40 if self.foreign else SHA,
                actor=dict(id=1),
                repository=dict(id=2),
                status="in_progress" if self.active else "completed",
                conclusion="success",
            )
        if "/runs?event=" in path:
            return dict(total_count=1, workflow_runs=[self.fetch("/runs/3")])
        raise AssertionError(path)


class GitHubTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = patch.dict(os.environ, {"GH_HOST": "github.com"})
        env.start()
        self.addCleanup(env.stop)

    def account(self, key):
        test = self.root / "roplu.test.cjs"
        test.write_bytes(SOURCE)
        cfg = dict(
            repository="owner/project", repository_id=2, commit=SHA, tag="checked"
        )
        if key == "github-actions":
            cfg["free_minutes_confirmed"] = True
        else:
            cfg.update(
                machine="small", devcontainer_sha256=sha256(CONTAINER).hexdigest()
            )
        ctx = Context(key, RUN, cfg, self.root, test, 30)
        account = Repo(ctx)
        ctx.command = account.command
        return ctx, account

    def test_pinned_actions_and_disposable_workspace(self):
        self.assertEqual(sha256(WORKFLOW).hexdigest(), gh.WORKFLOW_SHA256)
        for key in gh.SUPPORTED:
            ctx, account = self.account(key)
            gh.provision(ctx)
            gh.execute(ctx)
            with self.assertRaises(ValueError):
                gh.execute(ctx)
            gh.remove(ctx)
            gh.remove(ctx)
            self.assertEqual(len(account.posts), 1)
            self.assertFalse(account.active)
            self.assertTrue(ctx.state["gh_passed"])
            self.assertTrue(ctx.state["gh_removed"])
            if key == "github-codespaces":
                self.assertEqual(account.deleted, 1)
                self.assertNotIn(SOURCE, account.received)
            else:
                self.assertEqual(ctx.state["gh_job_id"], 6)

    def test_no_unapproved_dispatch(self):
        for change in ("public", "mutable", "workflow", "digest", "budget"):
            ctx, account = self.account("github-actions")
            if change == "public":
                account.private = False
            if change == "mutable":
                account.mutable = True
            if change == "workflow":
                account.workflow = b"other"
            if change == "digest":
                ctx.test.write_bytes(b"other")
            if change == "budget":
                ctx.config["free_minutes_confirmed"] = False
            with self.assertRaises(ValueError):
                gh.provision(ctx)
            gh.remove(ctx)
            self.assertEqual(account.posts, [])

    def test_missing_replies_are_reconciled_once(self):
        for key in gh.SUPPORTED:
            ctx, account = self.account(key)
            account.lost = True
            with self.assertRaises(ValueError):
                gh.provision(ctx)
                gh.execute(ctx)
            gh.remove(ctx)
            self.assertFalse(account.active)
            self.assertTrue(ctx.state["gh_removed"])
            self.assertEqual(
                len([p for p in account.posts if not p.endswith("/cancel")]), 1
            )
            self.assertEqual(account.deleted, int(key == "github-codespaces"))

    def test_refuse_foreign_replacement(self):
        for key in gh.SUPPORTED:
            ctx, account = self.account(key)
            gh.provision(ctx)
            if key == "github-actions":
                gh.execute(ctx)
            account.foreign = True
            with self.assertRaises(ValueError):
                gh.remove(ctx)
            self.assertEqual(account.deleted, 0)
            self.assertNotIn("gh_removed", ctx.state)

    def test_success_requires_the_test_step(self):
        ctx, account = self.account("github-actions")
        gh.provision(ctx)
        account.step = "skipped"
        with self.assertRaises(ValueError):
            gh.execute(ctx)
        gh.remove(ctx)
        self.assertNotIn("gh_passed", ctx.state)

    @unittest.skipUnless(
        shutil.which("node") and shutil.which("git"), "Node and Git required"
    )
    def test_real_node_runner_on_private_local_fixture(self):
        ctx, account = self.account("github-codespaces")
        gh.provision(ctx)
        gh.execute(ctx)
        gh.remove(ctx)
        subprocess.run(["git", "init", "--quiet"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "roplu.test.cjs"], cwd=self.root, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgSign=false",
                "-c",
                "core.hooksPath=/dev/null",
                "commit",
                "--quiet",
                "-m",
                "Test",
            ],
            cwd=self.root,
            check=True,
        )
        sha = (
            subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root)
            .strip()
            .decode()
        )
        script = (
            account.received.decode()
            .replace("'/workspaces/'+plan.repo", json.dumps(str(self.root)))
            .replace(SHA, sha)
        )
        result = subprocess.run(
            ["node", "-"],
            input=script.encode(),
            cwd=self.root,
            check=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(
            json.loads(result.stdout),
            {"run": RUN, "digest": sha256(SOURCE).hexdigest()},
        )
        ctx.test.write_bytes(b"changed")
        changed = subprocess.run(
            ["node", "-"],
            input=script.encode(),
            cwd=self.root,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(changed.returncode, 2)
