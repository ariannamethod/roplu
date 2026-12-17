"""Exercise the Azure Jobs adapter across a local CLI boundary, without Azure."""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu import providers
from roplu.state.config import IMAGE
from roplu.provisioning.core import Context, digest, verify_receipt
from roplu.evidence.records import canonical

# A new process for every az invocation. Only the staged job document crosses
# the create/start boundary. Run its actual command, args and environment.
_AZ = r"""#!/usr/bin/env node
const fs = require('node:fs');
const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const args = process.argv.slice(2);
process.chdir(process.env.HOME);
const file = 'job.json';
const read = path => JSON.parse(fs.readFileSync(path, 'utf8'));
const option = flag => {
    assert(args.includes(flag), flag);
    return args[args.indexOf(flag) + 1];
};
assert.deepEqual(args.slice(0, 2), ['containerapp', 'job']);
assert.equal(option('--output'), 'json');
assert.equal(option('--subscription'), '12345678-1234-1234-1234-123456789012');
assert.equal(option('--resource-group'), 'offline');
const base = '/subscriptions/' + option('--subscription') + '/resourceGroups/offline/providers/Microsoft.App/';
const operation = args[2];
let job = fs.existsSync(file) ? read(file) : null;
let response;
const event = {operation};
if (operation === 'list') {
    const m = /^\[\?name=='(roplu-[a-f0-9]{16})'\]\.\{id:id,tags:tags\}$/.exec(option('--query'));
    assert(m);
    if (job) assert.equal(m[1], job.name);
    response = job ? [{id:base + 'jobs/' + job.name, tags:job.tags}] : [];
    event.found = response.length;
} else if (operation === 'create') {
    assert(!job);
    job = read(option('--yaml'));
    assert.equal(job.name, option('--name'));
    assert.equal(job.properties.environmentId, base + 'managedEnvironments/private');
    assert.deepEqual(job.properties.configuration, {
        triggerType:'Manual', replicaTimeout:40, replicaRetryLimit:0,
        manualTriggerConfig:{parallelism:1, replicaCompletionCount:1}
    });
    assert.equal(job.properties.template.containers.length, 1);
    fs.writeFileSync(file, JSON.stringify(job), {flag:'wx'});
    response = {name:job.name, tags:job.tags};
} else {
    assert.equal(option('--name'), job.name);
    const execution = job.name + '-one';
    if (operation === 'start') {
        const [worker] = job.properties.template.containers;
        assert.deepEqual(worker.command, ['node']);
        assert.deepEqual(worker.env.map(v => v.name), ['ROPLU_CJS']);
        const env = Object.fromEntries(worker.env.map(v => [v.name, v.value]));
        const result = spawnSync(worker.command[0], worker.args, {
            env:{...env, PATH:process.env.PATH, TMPDIR:process.env.TMPDIR}, timeout:12000
        });
        assert.ifError(result.error);
        assert([0, 1].includes(result.status));
        assert.equal(result.stdout.length + result.stderr.length, 0);
        event.exit = result.status;
        event.image = worker.image;
        event.input = require('node:crypto').createHash('sha256')
            .update(Buffer.from(env.ROPLU_CJS, 'base64')).digest('hex');
        job.status = result.status === 0 ? 'Succeeded' : 'Failed';
        fs.writeFileSync(file, JSON.stringify(job));
        response = {name:execution};
    } else if (operation === 'execution') {
        assert.equal(args[3], 'show');
        assert.equal(option('--job-execution-name'), execution);
        response = {name:execution, properties:{status:job.status}};
    } else {
        assert.equal(operation, 'delete');
        assert(args.includes('--yes'));
        fs.unlinkSync(file);
    }
}
fs.appendFileSync('events.jsonl', JSON.stringify(event) + '\n');
if (response) console.log(JSON.stringify(response));
"""


class AzureJobRoundtripTests(unittest.TestCase):
    def setUp(self):
        node = shutil.which("node")
        if (
            not node
            or int(
                subprocess.check_output(
                    [node, "-p", "process.versions.node.split('.')[0]"],
                    env={},
                    timeout=5,
                )
            )
            < 24
        ):
            self.skipTest("Node 24+ required")
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = self.root / "runs"
        self.events = self.root / "events.jsonl"
        (self.root / "node").symlink_to(node)
        cli = self.root / "az"
        cli.write_text(_AZ)
        cli.chmod(0o700)
        # No real CLI, account settings or ambient credentials in child processes.
        env = dict.fromkeys(("PATH", "HOME", "TMPDIR"), str(self.root))
        self.enterContext(patch.dict(os.environ, env, clear=True))

    def exercise(self, expected, outcome):
        test = self.root / "approved.cjs"
        test.write_text(
            "require('node:test')('sum',()=>require('node:assert/strict')"
            f".equal(2+2,{expected}));\n"
        )
        config = dict(
            subscription="12345678-1234-1234-1234-123456789012",
            group="offline",
            location="eastus",
            environment="private",
            image=IMAGE,
        )
        plan, raw = providers.prepare("azure-jobs", config, test, 30, "roundtrip")
        args = (self.home, plan, config, raw, digest(canonical(plan)))
        ctx = providers.launch(*args)
        self.assertEqual((ctx.phase, ctx.result), ("closed", outcome))
        self.assertTrue(ctx.state["cloud_removed"])
        self.assertEqual(ctx.state["cloud_execution"], ctx.name + "-one")
        self.assertFalse((self.root / "job.json").exists())
        self.assertFalse(list(self.root.glob("roplu-*")))
        receipt = json.loads((ctx.directory / "receipt.json").read_bytes())
        self.assertEqual(receipt["cleanup"], "confirmed")
        reopened = Context.read(ctx.directory)
        self.assertEqual(receipt, reopened.receipt())
        self.assertEqual(
            verify_receipt(receipt, reopened.receipt()), outcome == "passed"
        )
        before = self.events.read_bytes()
        self.assertEqual(providers.launch(*args).receipt(), receipt)
        self.assertEqual(providers.cleanup(self.home, ctx.name).receipt(), receipt)
        self.assertEqual(self.events.read_bytes(), before)
        events = [json.loads(line) for line in before.splitlines()]
        self.assertEqual(
            [e["operation"] for e in events],
            ["list", "create", "list", "start", "execution", "list", "delete", "list"],
        )
        self.assertEqual(
            [e["found"] for e in events if e["operation"] == "list"], [0, 1, 1, 0]
        )
        self.assertEqual(events[3]["input"], digest(raw))
        self.assertEqual(events[3]["image"], IMAGE)
        self.assertEqual(events[3]["exit"], int(outcome != "passed"))

    def test_actual_node_pass_is_closed_once(self):
        self.exercise(4, "passed")

    def test_actual_node_failure_cannot_produce_a_passing_receipt(self):
        self.exercise(5, "unknown")
