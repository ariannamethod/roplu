"""No cloud credentials. Model a single private account with strict operation routing."""

import base64
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from roplu.provisioning.drivers import cloud as cloud
from roplu.provisioning import profiles
from roplu.provisioning.core import Context
from roplu.state.config import IMAGE

ACCOUNT = "123456789012"
SETTINGS = {
    "account": ACCOUNT,
    "region": "us-east-1",
    "role": f"arn:aws:iam::{ACCOUNT}:role/worker",
    "cluster": "tests",
    "definition": f"arn:aws:ecs:us-east-1:{ACCOUNT}:task-definition/demo:4",
    "subnet": "subnet-1234abcd",
    "security_group": "sg-1234abcd",
    "project": "test-project",
    "identity": "worker@test-project.iam.gserviceaccount.com",
    "image": IMAGE,
    "invoker": "caller@test-project.iam.gserviceaccount.com",
    "subscription": "12345678-1234-1234-1234-123456789012",
    "group": "test",
    "environment": "private",
    "location": "eastus",
    "app": "test-private",
}
RUN = "roplu-" + "a" * 16
TASK = f"arn:aws:ecs:us-east-1:{ACCOUNT}:task/tests/" + "a" * 32
TEST = b"require('node:test')('approved',()=>require('node:assert').equal(2+2,4));"


class Account:
    def __init__(self, ctx):
        self.ctx = ctx
        self.present = False
        self.submitted = False
        self.failed = False
        self.foreign = False
        self.removes = 0
        self.jobs = 0
        self.lost = False

    def command(self, argv, **kwargs):
        data = self.reply(argv)
        return json.dumps(data) if data is not None else ""

    def reply(self, a):
        ctx = self.ctx
        claim = ctx.state.get("cloud_claim")
        tag = "foreign" if self.foreign else claim
        source = base64.b64encode(TEST).decode()
        assert source not in " ".join(a)
        if a[0] == "aws":
            assert "--region" in a
            if a[1] == "sts":
                return dict(Account=ACCOUNT)
            if a[1] == "lambda":
                if a[2] == "list-functions":
                    return [cloud._lambda_arn(ctx)] if self.present else []
                if a[2] == "list-tags":
                    return dict(Tags={"roplu": tag})
                if a[2] == "create-function":
                    assert "roplu=" + claim in a
                    archive = Path(
                        a[a.index("--zip-file") + 1].removeprefix("fileb://")
                    )
                    assert archive.is_file()
                    self.present = True
                    if self.lost:
                        raise ValueError()
                    return dict(FunctionArn=cloud._lambda_arn(ctx))
                if a[2] == "wait":
                    return None
                if a[2] == "invoke":
                    self.jobs += 1
                    payload = Path(a[a.index("--payload") + 1].removeprefix("fileb://"))
                    assert json.loads(payload.read_bytes())["source"] == source
                    reply = Path(a[a.index("--cli-read-timeout") + 2])
                    reply.write_text(json.dumps(dict(run=RUN, passed=True)))
                    return (
                        dict(StatusCode=200, FunctionError="Unhandled")
                        if self.failed
                        else dict(StatusCode=200)
                    )
                if a[2] == "delete-function":
                    self.present = False
                    self.removes += 1
                    return None
            if a[2] == "describe-task-definition":
                return dict(
                    taskDefinition=dict(
                        taskDefinitionArn=SETTINGS["definition"],
                        networkMode="awsvpc",
                        compatibilities=["FARGATE"],
                        containerDefinitions=[dict(name="worker", image=IMAGE)],
                    )
                )
            if a[2] == "run-task":
                assert (
                    json.loads(a[a.index("--network-configuration") + 1])[
                        "awsvpcConfiguration"
                    ]["assignPublicIp"]
                    == "DISABLED"
                )
                assert (
                    a[a.index("--started-by") + 1]
                    == claim
                    == a[a.index("--client-token") + 1]
                )
                assert (
                    source
                    in Path(
                        a[a.index("--overrides") + 1].removeprefix("file://")
                    ).read_text()
                )
                self.jobs += 1
                self.present = self.lost
                if self.lost:
                    raise ValueError()
                return dict(tasks=[dict(taskArn=TASK)])
            if a[2] == "list-tasks":
                return dict(taskArns=[TASK] if self.present else [])
            if a[2] == "describe-tasks":
                return dict(
                    tasks=[
                        dict(
                            taskArn=TASK,
                            startedBy=tag,
                            taskDefinitionArn=SETTINGS["definition"],
                            lastStatus="RUNNING" if self.present else "STOPPED",
                            stopCode="EssentialContainerExited",
                            containers=[dict(name="worker", exitCode=int(self.failed))],
                        )
                    ]
                )
            if a[2] == "stop-task":
                self.present = False
                self.removes += 1
                return None
        if a[0] == "gcloud":
            if a[1] == "auth":
                assert "--audiences=https://" + RUN + "-one.run.app" in a
                return "temporary-token"
            if a[2] == "deploy" or a[3] == "create":
                assert "roplu=" + claim in "".join(a)
                if a[2] == "deploy":
                    assert (
                        "--ingress=internal" in a and "--no-allow-unauthenticated" in a
                    )
                assert (
                    source
                    in Path(
                        next(v for v in a if v.startswith("--env-vars-file=")).split(
                            "=", 1
                        )[1]
                    ).read_text()
                )
                self.present = True
                return None
            if a[3] == "list":
                return (
                    [
                        dict(
                            metadata=dict(
                                uid="1",
                                name=RUN,
                                labels=dict(roplu=tag),
                                annotations={"run.googleapis.com/ingress": "internal"},
                            ),
                            status=dict(url="https://" + RUN + "-one.run.app"),
                        )
                    ]
                    if self.present
                    else []
                )
            if a[3] in ("execute", "executions"):
                execution = dict(
                    metadata=dict(
                        name=RUN + "-exec",
                        uid="execution-1",
                        labels={
                            "run.googleapis.com/job": RUN,
                            "run.googleapis.com/jobUid": "1",
                            "roplu": tag,
                        },
                    ),
                    status=dict(
                        succeededCount=int(not self.failed),
                        conditions=[dict(type="Completed", status="True")],
                    ),
                )
                if a[3] == "execute":
                    self.jobs += 1
                    assert "--wait" in a
                    return execution
                if a[4] == "describe":
                    assert a[5] == RUN + "-exec"
                    return execution
                assert a[4] == "list" and "--job=" + RUN in a
                return [execution]
            if a[3] == "delete":
                self.present = False
                self.removes += 1
                return None
        if a[0] == "az":
            assert "--subscription" in a
            if a[1] == "rest":
                method = a[a.index("--method") + 1]
                url = a[a.index("--url") + 1].split("?")[0]
                if url.endswith("/listkeys"):
                    return dict(properties={"default": "temporary-key"})
                if method == "put":
                    spec = json.loads(Path(a[a.index("--body") + 1][1:]).read_bytes())
                    assert (
                        spec["properties"]["config"]["bindings"][0]["authLevel"]
                        == "function"
                    )
                    self.present = True
                    return {}
                if method == "delete":
                    self.present = False
                    self.removes += 1
                    return {}
                if url.endswith("/functions"):
                    return dict(
                        value=[
                            dict(
                                id=cloud._app(ctx) + "/functions/" + RUN,
                                properties=dict(
                                    config=dict(
                                        bindings=[
                                            dict(
                                                type="httpTrigger",
                                                route=RUN + "/" + tag,
                                                authLevel="function",
                                            )
                                        ]
                                    )
                                ),
                            )
                        ]
                        if self.present
                        else []
                    )
                return dict(
                    id=cloud._app(ctx),
                    properties=dict(
                        publicNetworkAccess="Disabled",
                        httpsOnly=True,
                        defaultHostName="test-private.azurewebsites.net",
                    ),
                )
            if a[3] == "create":
                spec = json.loads(Path(a[a.index("--yaml") + 1]).read_bytes())
                assert spec["properties"]["configuration"]["replicaRetryLimit"] == 0
                assert source in json.dumps(spec)
                self.present = True
                return spec
            if a[3] == "list":
                return (
                    [
                        dict(
                            id=cloud._group(ctx) + "Microsoft.App/jobs/" + RUN,
                            tags=dict(roplu=tag),
                        )
                    ]
                    if self.present
                    else []
                )
            if a[3] == "start":
                self.jobs += 1
                return dict(name=RUN + "-exec")
            if a[3] == "execution":
                return dict(
                    name=RUN + "-exec",
                    properties=dict(status="Failed" if self.failed else "Succeeded"),
                )
            if a[3] == "delete":
                self.present = False
                self.removes += 1
                return None
        raise AssertionError(a[:3])

    def post(self, ctx, host, path, header, body):
        self.jobs += 1
        assert path.endswith(ctx.state["cloud_claim"])
        assert host.endswith(".azurewebsites.net") or host.endswith(".run.app")
        cloud._result(ctx, dict(run=RUN, passed=not self.failed))


class CloudTests(unittest.TestCase):
    def account(self, key):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        test = root / "x.cjs"
        test.write_bytes(TEST)
        config = {k: SETTINGS[k] for k in cloud._FIELDS[key].split()}
        if key.startswith("gcp-"):
            config["region"] = "us-central1"
        ctx = Context(
            key, RUN, config, root, test, 30, plan=profiles.resolve(key, config)
        )
        account = Account(ctx)
        ctx.command = account.command
        return ctx, account

    def test_lifecycles(self):
        for key in cloud.SUPPORTED:
            for failure in (True, False):
                with self.subTest(key=key, failure=failure):
                    ctx, account = self.account(key)
                    account.failed = failure
                    cloud.provision(ctx)
                    with patch.object(cloud, "_post", account.post):
                        if failure:
                            with self.assertRaises(ValueError):
                                cloud.execute(ctx)
                        else:
                            cloud.execute(ctx)
                        with self.assertRaises(ValueError):
                            cloud.execute(ctx)
                    self.assertEqual(account.jobs, 1)
                    self.assertEqual(ctx.state.get("cloud_passed", False), not failure)
                    cloud.remove(ctx)
                    cloud.remove(ctx)
                    self.assertFalse(account.present)
                    self.assertEqual(account.removes, int(key != "aws-ecs"))
                    self.assertTrue(ctx.state["cloud_removed"])
                    self.assertNotIn(
                        "temporary-", (ctx.directory / "journal.json").read_text()
                    )

    def test_never_delete_replacements(self):
        for key in cloud.SUPPORTED:
            with self.subTest(key=key):
                ctx, account = self.account(key)
                cloud.provision(ctx)
                if key == "aws-ecs":
                    cloud.execute(ctx)
                account.foreign = True
                with self.assertRaises(ValueError):
                    cloud.remove(ctx)
                self.assertEqual(account.removes, 0)
                self.assertNotIn("cloud_removed", ctx.state)

    def test_lost_provision_and_launch(self):
        for key in ("aws-ecs", "aws-lambda"):
            ctx, account = self.account(key)
            account.lost = True
            with self.assertRaises(ValueError):
                cloud.provision(ctx)
                cloud.execute(ctx)
            self.assertTrue(account.present)
            cloud.remove(ctx)
            self.assertFalse(account.present)
            self.assertEqual(account.removes, 1)

    def test_execution_readback_must_match_exact_submission(self):
        for mismatch in ("name", "uid", "job", "claim", "list", "replaced", "empty"):
            with self.subTest(mismatch=mismatch):
                ctx, account = self.account("gcp-run")
                cloud.provision(ctx)
                reply = account.reply

                def changed(args):
                    row = reply(args)
                    if args[3] == "execute" and mismatch == "empty":
                        return None
                    if args[3] == "executions" and args[4] == "describe":
                        meta = row["metadata"]
                        if mismatch == "name":
                            meta["name"] = RUN + "-old"
                        if mismatch == "uid":
                            meta["uid"] = "old-execution"
                        if mismatch == "job":
                            meta["labels"]["run.googleapis.com/jobUid"] = "replaced"
                        if mismatch == "claim":
                            meta["labels"]["roplu"] = "foreign"
                    if (
                        args[3] == "list"
                        and account.jobs == 1
                        and mismatch == "replaced"
                    ):
                        row[0]["metadata"]["uid"] = "replacement"
                    if (
                        args[3] == "executions"
                        and args[4] == "list"
                        and mismatch == "list"
                    ):
                        row[0]["metadata"]["uid"] = "previous-execution"
                    return row

                with patch.object(account, "reply", side_effect=changed):
                    with self.assertRaises(ValueError):
                        cloud.execute(ctx)
                self.assertEqual(account.jobs, 1)
                self.assertNotIn("cloud_passed", ctx.state)
                cloud.remove(ctx)
                self.assertFalse(account.present)

    def test_lost_run_task_when_job_already_stopped(self):
        foreign = TASK[:-32] + "b" * 32
        for outcome in (
            "exact",
            "ambiguous",
            "foreign",
            "other-definition",
            "partial",
            "truncated",
            "empty",
        ):
            with self.subTest(outcome=outcome):
                ctx, account = self.account("aws-ecs")
                account.lost = True
                cloud.provision(ctx)
                with self.assertRaises(ValueError):
                    cloud.execute(ctx)
                # The launch reply vanished, then the task completed before
                # the first status read. A normal startedBy search is empty.
                account.present = False
                self.assertNotIn("cloud_task", ctx.state)
                reply = account.reply

                def recent(args):
                    if args[2] == "list-tasks" and "--desired-status" in args:
                        self.assertNotIn("--started-by", args)
                        self.assertEqual(
                            args[args.index("--desired-status") + 1], "STOPPED"
                        )
                        self.assertEqual(args[args.index("--max-items") + 1], "100")
                        return dict(
                            taskArns=[] if outcome == "empty" else [foreign, TASK],
                            NextToken="more" if outcome == "truncated" else None,
                        )
                    if args[2] == "describe-tasks" and "--query" in args:
                        self.assertIn(TASK, args)
                        self.assertIn(foreign, args)
                        claim = ctx.state["cloud_claim"]
                        return dict(
                            tasks=[
                                dict(
                                    taskArn=foreign,
                                    startedBy=claim
                                    if outcome == "ambiguous"
                                    else "other",
                                    taskDefinitionArn=SETTINGS["definition"],
                                ),
                                dict(
                                    taskArn=TASK,
                                    startedBy="other"
                                    if outcome == "foreign"
                                    else claim,
                                    taskDefinitionArn="unreviewed"
                                    if outcome == "other-definition"
                                    else SETTINGS["definition"],
                                ),
                            ],
                            failures=[{}] if outcome == "partial" else [],
                        )
                    self.assertNotEqual(args[2], "stop-task")
                    return reply(args)

                with patch.object(account, "reply", side_effect=recent):
                    if outcome == "exact":
                        cloud.remove(ctx)
                        self.assertEqual(ctx.state["cloud_task"], TASK)
                        self.assertTrue(ctx.state["cloud_removed"])
                    else:
                        with self.assertRaises(ValueError):
                            cloud.remove(ctx)
                        self.assertNotIn("cloud_task", ctx.state)
                        self.assertNotIn("cloud_removed", ctx.state)
                self.assertEqual(account.jobs, 1)
                self.assertEqual(account.removes, 0)
                self.assertNotIn("cloud_passed", ctx.state)

    def test_missing_ack_is_not_cleanup(self):
        ctx, account = self.account("aws-lambda")
        account.lost = True
        with self.assertRaises(ValueError):
            cloud.provision(ctx)
        account.present = False
        with self.assertRaises(ValueError):
            cloud.remove(ctx)
        self.assertNotIn("cloud_removed", ctx.state)

    def test_no_collision_or_mutated_scope(self):
        for key in cloud.SUPPORTED:
            ctx, account = self.account(key)
            if key != "aws-ecs":
                account.foreign = account.present = True
                with self.assertRaises(ValueError):
                    cloud.provision(ctx)
                cloud.remove(ctx)
                self.assertEqual(account.removes, 0)
                account.foreign = account.present = False
            cloud.provision(ctx)
            ctx.config["project"] = "other-project"
            with self.assertRaises(ValueError):
                cloud.remove(ctx)
            self.assertEqual(account.removes, 0)

    def test_bad_config_and_workload(self):
        ctx, _ = self.account("aws-ecs")
        ctx.config["account"] = "987654321098"
        with self.assertRaises(ValueError):
            cloud.validate(ctx)
        ctx, _ = self.account("gcp-run")
        ctx.config["image"] = "node:24"
        with self.assertRaises(ValueError):
            cloud.validate(ctx)
        ctx, _ = self.account("azure-jobs")
        ctx.test.write_bytes(b"a" * 4097)
        with self.assertRaises(ValueError):
            cloud.validate(ctx)

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_real_node_entrypoints(self):
        node = shutil.which("node")
        major = int(
            subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])
        )
        if major < 24:
            self.skipTest("Node 24+ required")
        ctx, _ = self.account("gcp-run")
        ctx.state["cloud_claim"] = "a" * 32
        for test, passed in [(TEST, True), (b"throw Error('failure')", False)]:
            source = base64.b64encode(test).decode()
            env = {"ROPLU_CJS": source, "TMPDIR": str(ctx.directory)}
            for tail, expression in [
                (cloud._JOB, ""),
                (
                    cloud._LAMBDA,
                    "exports.handler({source:process.env.ROPLU_CJS}).then(r=>process.exitCode=Number(!r.passed))",
                ),
                (
                    cloud._FUNCTION,
                    "const c={};module.exports(c,{body:{source:process.env.ROPLU_CJS}}).then(()=>process.exitCode=Number(!c.res.body.passed))",
                ),
            ]:
                script = cloud._script(ctx, tail) + expression
                run = subprocess.run(
                    [node, "-e", script], env=env, capture_output=True, timeout=12
                )
                self.assertEqual(run.returncode, int(not passed), run.stderr)
                self.assertEqual(run.stdout, b"")
                self.assertFalse(list(ctx.directory.glob("roplu-*")))

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_service_endpoint_locally(self):
        import http.client
        import selectors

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
        ctx, _ = self.account("gcp-services")
        ctx.state["cloud_claim"] = "a" * 32
        script = cloud._script(ctx, cloud._SERVICE).replace(
            ".listen(Number(process.env.PORT));",
            ".listen(0,'127.0.0.1',function(){console.log(this.address().port)});",
        )
        env = {"ROPLU_CJS": cloud._payload(ctx), "TMPDIR": str(ctx.directory)}
        with subprocess.Popen(
            [node, "-e", script], env=env, stdout=subprocess.PIPE
        ) as proc:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    self.assertTrue(selector.select(timeout=8))
                    port = int(proc.stdout.readline())
                for path, status in [
                    ("/wrong", 404),
                    ("/" + "a" * 32, 200),
                    ("/" + "a" * 32, 404),
                ]:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    try:
                        conn.request("POST", path, b"{}")
                        answer = conn.getresponse()
                        self.assertEqual(answer.status, status)
                        if status == 200:
                            cloud._result(ctx, json.loads(answer.read()))
                    finally:
                        conn.close()
            finally:
                proc.terminate()
                proc.wait(timeout=5)
        self.assertFalse(list(ctx.directory.glob("roplu-*")))

    def test_stale_result_never_matches(self):
        ctx, _ = self.account("aws-lambda")
        for reply in (
            {"run": "roplu-" + "f" * 16, "passed": True},
            {"run": ctx.name, "passed": 1},
        ):
            with self.assertRaises(ValueError):
                cloud._result(ctx, reply)
