"""Provider lifecycle checks with isolated peer stores and explicit transport fixtures."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu import link_worker
from roplu.workers import peers
from roplu.provisioning.drivers import hosts as hosts
from roplu.execution import workload
from roplu.state.db import Database
from roplu.execution.docker import Docker
from roplu.provisioning.core import Context


class HostTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name).resolve()
        case = self.path / "job.test.cjs"
        case.write_text(next(iter(json.loads(workload.demo()).values())))
        self.ctx = Context(
            "debian",
            "roplu-" + "a" * 16,
            {
                "controller": str(self.path / "controller"),
                "peer": "worker",
                "builtin": True,
            },
            self.path,
            case,
            1,
        )
        self.worker = Database(self.path / "remote")
        self.engine = FakeEngine()
        self.actions = []
        self.drop = False
        self.enterContext(patch.object(peers, "ssh", side_effect=self.channel))

    def channel(self, destination, request):
        self.actions.append(request["action"])
        response = link_worker.respond(self.worker, self.engine, request)
        if self.drop and request["action"] == "run":
            raise TimeoutError
        return response

    def enroll(self):
        self.db = Database(self.path / "controller")
        peers.exchange(
            self.db,
            "worker",
            "enroll",
            platform=self.ctx.platform,
            destination="worker.invalid",
        )

    def run_paired(self):
        self.enroll()
        self.drop = True
        hosts.validate(self.ctx)
        hosts.provision(self.ctx)
        hosts.execute(self.ctx)
        hosts.remove(self.ctx)
        hosts.remove(self.ctx)
        self.assertEqual(self.actions, ["enroll", "heartbeat", "run", "recover"])
        self.assertEqual(self.ctx.state["peer_terminal"], "RELEASED")
        self.assertRegex(self.ctx.state["result_sha256"], "^[a-f0-9]{64}$")
        self.assertEqual(peers.exchange(self.db, "worker", "heartbeat")["eligible"], 1)
        with self.db.read() as conn:
            job = peers.checked_receipt(conn, self.ctx.state["peer_attempt"])
        return job

    def test_debian_recovery_keeps_original_enrollment(self):
        self.run_paired()

    @unittest.skipUnless(os.environ.get("ROPLU_DOCKER") == "1", "set ROPLU_DOCKER=1")
    def test_docker_peer_recovers_lost_reply(self):
        self.engine = Docker()
        job = self.run_paired()
        self.assertIsNone(
            self.engine.inspect(job["id"], job["record"]["attempt"]["container_id"])
        )

    def test_nas_approved_custom_source(self):
        self.ctx.platform = "nas"
        self.ctx.config["builtin"] = False
        self.ctx.test.write_text("require('node:test')('fixture', () => {});\n")
        path = self.worker.home / "approved" / hosts._revision(self.ctx)[7:]
        path.mkdir(parents=True)
        (path / self.ctx.test.name).write_bytes(self.ctx.test.read_bytes())
        self.run_paired()

    def test_reject_changed_source_or_peer(self):
        self.enroll()
        self.ctx.platform = "nas"
        with self.assertRaises(ValueError):
            hosts.validate(self.ctx)
        self.ctx.platform = "debian"
        self.ctx.test.write_text("different")
        with self.assertRaises(ValueError):
            hosts.validate(self.ctx)
        self.assertEqual(self.actions, ["enroll"])

    def test_unapproved_work_is_fenced(self):
        self.enroll()
        self.ctx.config["builtin"] = False
        hosts.provision(self.ctx)
        with self.assertRaises(ValueError):
            hosts.execute(self.ctx)
        hosts.remove(self.ctx)
        self.assertEqual(self.ctx.state["peer_terminal"], "NOT_STARTED")

    def cloud(self, key):
        self.ctx.platform = key
        self.ctx.config = {"user": "ropluadmin", "builtin": True}
        if key == "digitalocean":
            self.ctx.config["target"] = {
                "image": "12",
                "region": "nyc1",
                "size": "s-1vcpu-1gb",
                "vpc_uuid": "10000000-0000-0000-0000-000000000000",
                "ssh_key_id": "120",
            }
        else:
            self.ctx.config["target"] = {k: "mock" for k in hosts._TF[key][2].split()}

    def test_droplet_deletes_verified_id(self):
        self.cloud("digitalocean")
        entry = {
            "name": self.ctx.name,
            "id": 12,
            "status": "active",
            "vpc_uuid": self.ctx.config["target"]["vpc_uuid"],
            "networks": {
                "v4": [{"type": "private", "ip_address": "10.2.1.1"}],
                "v6": [],
            },
        }
        record = json.dumps([entry])
        with patch.object(
            self.ctx, "command", side_effect=["[]", record, record, record, "", "[]"]
        ) as command:
            hosts.provision(self.ctx)
            hosts.execute(self.ctx)
            hosts.remove(self.ctx)
            hosts.remove(self.ctx)
        self.assertIn(
            "--enable-public-networking=false", command.call_args_list[1].args[0]
        )
        self.assertEqual(
            command.call_args_list[4].args[0][3:6], ["delete", "12", "--force"]
        )
        self.assertEqual(command.call_count, 6)

    def test_droplet_never_deletes_an_unverified_id(self):
        self.cloud("digitalocean")
        self.ctx.save(vm_requested=True, droplet_id=11)
        with patch.object(
            self.ctx,
            "command",
            return_value=json.dumps([{"id": 12, "name": self.ctx.name}]),
        ) as command:
            with self.assertRaises(ValueError):
                hosts.remove(self.ctx)
            self.assertEqual(command.call_count, 1)
        self.assertFalse(self.ctx.state.get("host_cleanup_confirmed"))

    def test_isolate_terraform_roots(self):
        for key in hosts._TF:
            with self.subTest(key=key):
                self.ctx.directory = self.path / key
                self.ctx.directory.mkdir()
                self.cloud(key)
                hosts.validate(self.ctx)
                hosts._prepare(self.ctx)
                root = hosts._root(self.ctx)
                self.assertIn("prevent_destroy = true", (root / "main.tf").read_text())
                self.assertEqual(
                    (root / "session_override.tf")
                    .read_text()
                    .count("prevent_destroy = false"),
                    len(hosts._addresses(self.ctx)),
                )
                with self.assertRaises(FileExistsError):
                    hosts._prepare(self.ctx)
                (root / "changed.tf").write_text("")
                with self.assertRaises(ValueError):
                    hosts._tf(self.ctx, "show")

    def test_refuse_unowned_delete_and_unexpected_actions(self):
        self.cloud("aws-ec2")
        self.ctx.save(vm_ids={"aws_instance.host[0]": "i-id"})
        for address, action, owner, identity in [
            ("aws_instance.host[0]", ["delete"], "old-host", "i-id"),
            ("aws_instance.host[0]", ["delete"], self.ctx.name, "i-other"),
            ("aws_instance.host[0]", ["delete", "create"], self.ctx.name, "i-id"),
            ("aws_vpc.host[0]", ["delete"], self.ctx.name, "i-id"),
        ]:
            plan = {
                "resource_changes": [
                    {
                        "address": address,
                        "change": {
                            "actions": action,
                            "before": {"id": identity, "tags": {"Name": owner}},
                        },
                    }
                ]
            }
            with patch.object(hosts, "_tf", side_effect=["", json.dumps(plan)]) as tf:
                with self.assertRaises(ValueError):
                    hosts._plan(self.ctx, destroy=True)
                self.assertEqual(tf.call_count, 2)

    def test_unconfirmed_create_remains_unresolved(self):
        self.cloud("aws-ec2")
        self.ctx.save(vm_requested=True)
        with self.assertRaises(ValueError):
            hosts.remove(self.ctx)
        self.assertFalse(self.ctx.state.get("host_cleanup_confirmed"))

    def test_disposable_requires_verified_runtime(self):
        self.ctx.config = {
            "mode": "disposable-ssh",
            "ssh": "approved-host",
            "runtime_archive": str(self.ctx.test),
            "runtime_sha256": "0" * 64,
        }
        with self.assertRaises(ValueError):
            hosts.validate(self.ctx)
        self.assertFalse(self.actions)

    def test_disposable_retires_only_own_peer(self):
        self.ctx.config = {
            "mode": "disposable-ssh",
            "ssh": "approved-host",
            "builtin": True,
        }
        calls = []

        def remote(ctx, command, stdin=None):
            calls.append(command)
            if "from roplu.link_worker" in command:
                return json.dumps(self.channel("approved-host", json.loads(stdin)))
            return ""

        with patch.object(hosts, "_remote", side_effect=remote):
            hosts.provision(self.ctx)
            hosts.execute(self.ctx)
            original_save = self.ctx.save

            def interrupt(**values):
                if values.get("session_revoked"):
                    raise InterruptedError
                original_save(**values)

            with patch.object(self.ctx, "save", side_effect=interrupt):
                with self.assertRaises(ValueError):
                    hosts.remove(self.ctx)
            hosts.remove(self.ctx)
            hosts.remove(self.ctx)
        self.assertEqual(self.actions, ["enroll", "run", "revoke"])
        self.assertTrue(self.ctx.state["session_absent"])
        self.assertIn(hosts._OWNED, calls[-2])
        self.assertIn('! -e "$dir"', calls[-1])
        self.assertTrue((self.ctx.directory / "execution.json").exists())

    def test_new_session_refuses_existing_owner(self):
        self.ctx.config = {
            "mode": "disposable-ssh",
            "ssh": "approved-host",
            "builtin": True,
        }
        with patch.object(hosts, "_remote", side_effect=ValueError) as call:
            with self.assertRaises(ValueError):
                hosts.provision(self.ctx)
            with self.assertRaises(ValueError):
                hosts.remove(self.ctx)
            self.assertIn("mkdir", call.call_args_list[0].args[1])
            self.assertIn(hosts._OWNED, call.call_args_list[1].args[1])
        self.assertFalse(self.ctx.state.get("host_cleanup_confirmed"))

    def test_terraform_readback_checks_original_ids_after_destroy(self):
        self.cloud("aws-ec2")
        address = "aws_instance.host[0]"
        attrs = {"tags": {"Name": self.ctx.name}, "id": "i-1", "private_ip": "10.0.0.6"}
        creation = {
            "address": address,
            "change": {"before": None, "actions": ["create"]},
        }
        removal = {
            "address": address,
            "change": {"before": attrs, "after": None, "actions": ["delete"]},
        }
        state = {
            "values": {
                "root_module": {"resources": [{"address": address, "values": attrs}]}
            }
        }

        def reply(ctx, *args):
            if args[0] == "show":
                if args[-1] == "create.tfplan":
                    return json.dumps({"resource_changes": [creation]})
                if args[-1] == "retire.tfplan":
                    return json.dumps({"resource_changes": [removal]})
                if args[-1] == "readback.tfplan":
                    return json.dumps({"resource_drift": [removal] if verified else []})
                return json.dumps(state)
            if args[0] == "apply":
                (hosts._root(ctx) / "terraform.tfstate").write_bytes(
                    b"prior" if args[-1] == "create.tfplan" else b"empty"
                )
            return ""

        verified = False
        with patch.object(hosts, "_tf", side_effect=reply) as tf:
            hosts.provision(self.ctx)
            hosts.execute(self.ctx)
            with self.assertRaises(ValueError):
                hosts.remove(self.ctx)
            self.assertFalse(self.ctx.state.get("host_cleanup_confirmed"))
            verified = True
            with patch.object(hosts, "_plan", return_value={}):
                hosts.remove(self.ctx)
        self.assertEqual(
            sum(
                c.args[-1] == "retire.tfplan" and c.args[1] == "apply"
                for c in tf.call_args_list
            ),
            1,
        )
        self.assertIn("provider_absence_sha256", self.ctx.state)
        self.assertEqual(
            (hosts._root(self.ctx) / "before-retirement.tfstate").read_bytes(), b"prior"
        )

    @unittest.skipUnless(
        os.getenv("ROPLU_TF_LOCAL_MIRROR"),
        "supply an offline Terraform local-provider mirror",
    )
    def test_real_terraform_lost_create_and_destroy_replies(self):
        """Use local_file as the disposable resource. No cloud or SSH calls."""
        self.cloud("aws-ec2")
        ctx = self.ctx
        ctx.timeout = 30
        mirror = Path(os.environ["ROPLU_TF_LOCAL_MIRROR"]).resolve(strict=True)
        original_prepare = hosts._prepare

        def local_source(ctx):
            original_prepare(ctx)
            root = hosts._root(ctx)
            (root / "main.tf").write_text("""
terraform {
  required_providers {
    local = { source = "hashicorp/local", version = "= 2.6.1" }
  }
}
variable "create_host" { type = bool }
variable "target" { type = map(string) }
resource "local_file" "host" {
  count = var.create_host ? 1 : 0
  filename = var.target.node_id
  content = var.target.node_id
  lifecycle { prevent_destroy = true }
}
""")
            (root / "session_override.tf").write_text(
                'resource "local_file" "host" {\n  lifecycle { prevent_destroy = false }\n}\n'
            )
            (root / "cli.tfrc").write_text(
                "disable_checkpoint = true\nprovider_installation {\n  filesystem_mirror { path = "
                + json.dumps(str(mirror))
                + " }\n}\n"
            )
            (root / ".terraform.lock.hcl").write_bytes(
                (hosts._SOURCE / "cloud/tests/local.lock.hcl").read_bytes()
            )
            ctx.save(tf_inputs=hosts._inputs(ctx))

        original_command = ctx.command
        applied = []

        def lose(argv, **kwargs):
            result = original_command(argv, **kwargs)
            if "apply" in argv:
                applied.append(argv[-1])
                raise ValueError("simulated lost apply reply")
            return result

        def identity(ctx, address, data):
            self.assertEqual(address, "local_file.host[0]")
            self.assertEqual(data["filename"], ctx.name)

        with (
            patch.dict(hosts._TF, {"aws-ec2": ("aws", "local_file", "unused")}),
            patch.object(hosts, "_prepare", side_effect=local_source),
            patch.object(hosts, "_check_identity", side_effect=identity),
            patch.object(ctx, "command", side_effect=lose),
        ):
            with self.assertRaisesRegex(ValueError, "lost apply reply"):
                hosts._terraform_create(ctx)
            created = hosts._root(ctx) / ctx.name
            self.assertEqual(created.read_text(), ctx.name)
            self.assertFalse(ctx.state.get("vm_ids"))
            with self.assertRaisesRegex(ValueError, "lost apply reply"):
                hosts.remove(ctx)
            self.assertFalse(created.exists())
            self.assertFalse(ctx.state.get("host_cleanup_confirmed"))
            hosts.remove(ctx)
            self.assertIn("provider_absence_sha256", ctx.state)
            self.assertEqual(applied, ["create.tfplan", "retire.tfplan"])
