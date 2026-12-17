"""Replay ambiguous private-VM operations offline, including journal recovery."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from roplu.provisioning.drivers import gce as gce
from roplu.provisioning.drivers import island as island
from roplu.provisioning.drivers import oci as oci
from roplu.provisioning import profiles
from roplu.provisioning.core import Context, digest
from roplu.evidence.records import canonical


class Retirement(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.directory = Path(root) / ("roplu-" + "b" * 16)
        self.directory.mkdir()
        self.enterContext(patch("time.sleep"))
        self.enterContext(
            patch.object(
                Context, "command", side_effect=AssertionError("unexpected CLI")
            )
        )
        self.visible_after = None
        self.deleted = []

    def context(self, platform, **config):
        job = self.directory / "job.py"
        job.write_bytes(b"assert 2 + 2 == 4\n")
        config["mode"] = "isolated-python"
        plan = dict(
            platform=platform,
            kind="python",
            timeout=120,
            config_sha256=digest(canonical(config)),
            test_sha256=digest(job.read_bytes()),
        )
        if "image" in config:
            plan.update(profiles.resolve(platform, config))
        return Context(
            platform,
            self.directory.name,
            config,
            self.directory,
            job,
            120,
            plan=plan,
            phase="provisioning",
        )

    def listing(self, item):
        if self.visible_after is None or self.deleted:
            return []
        if self.visible_after:
            self.visible_after -= 1
            return []
        return [item]

    def recover_network(self, ctx, key, identity):
        # An accepted create has no reply. A full sweep returns nothing.
        with self.assertRaisesRegex(ValueError, "lost reply"):
            island.provision(ctx)
        prior = Context.read(self.directory)
        with self.assertRaises(ValueError):
            island.remove(prior)
        self.assertNotIn("remaining", prior.state)
        self.assertEqual(self.deleted, [])

        # Retrying cleanup from disk sees two more empty reads before discovery.
        self.visible_after = 2
        island.remove(Context.read(self.directory))
        recovered = Context.read(self.directory)
        self.assertEqual(recovered.state[key], identity)
        self.assertTrue(recovered.state["remaining"])
        self.assertFalse(any(recovered.state["remaining"].values()))
        self.assertEqual(self.deleted, [identity])
        island.remove(recovered)
        self.assertEqual(self.deleted, [identity])

    def test_ec2_lost_create_and_delayed_vpc(self):
        ctx = self.context(
            "aws-ec2",
            account="123456789012",
            region="us-east-1",
            image="ami-" + "1" * 17,
        )

        def aws(ctx, op, *args):
            if op == "get-caller-identity":
                return {"Account": ctx.config["account"]}
            if op == "describe-images":
                return {
                    "Images": [
                        dict(
                            OwnerId="136693071363",
                            Name="debian-13-amd64-test",
                            State="available",
                        )
                    ]
                }
            if op == "create-vpc":
                raise ValueError("lost reply")
            if op == "delete-vpc":
                self.deleted.append(args[-1])
                return {}
            if op == "describe-vpcs":
                tags = [{"Key": "RopluTrial", "Value": ctx.name}]
                return {"Vpcs": self.listing(dict(VpcId="vpc-123", Tags=tags))}
            field = {
                "describe-subnets": "Subnets",
                "describe-instances": "Reservations",
                "describe-network-interfaces": "NetworkInterfaces",
                "describe-volumes": "Volumes",
            }[op]
            return {field: []}

        with patch.object(island, "aws", side_effect=aws):
            self.recover_network(ctx, "network", "vpc-123")

    def test_gce_lost_create_and_delayed_network(self):
        ctx = self.context(
            "gcp-compute",
            project="test-project",
            zone="us-west1-a",
            image="debian-13-trixie-v20260601",
        )

        def call(ctx, *args):
            if args == ("project-info", "describe"):
                return {"name": ctx.config["project"]}
            if args[:2] == ("networks", "create"):
                raise ValueError("lost reply")
            if args[:2] == ("networks", "delete"):
                self.assertEqual(args[2], ctx.name)
                self.deleted.append("123")
                return {}
            if args[:2] == ("networks", "list"):
                return self.listing(dict(name=ctx.name, description=ctx.name, id="123"))
            self.assertIn("list", args)
            return []

        with patch.object(gce, "_call", side_effect=call):
            self.recover_network(ctx, "net", "123")

    def region(self, ctx):
        r = Mock()
        r.ad = "AD-1"
        r.name = ctx.name
        r.params = {"display_name": ctx.name}
        r.sdk.exceptions.ServiceError = RuntimeError
        r.all.return_value = []
        self.enterContext(patch.object(oci, "Region", return_value=r))
        return r

    def test_oci_lost_create_and_delayed_vcn(self):
        ctx = self.context("oci", image="Canonical-Ubuntu-24.04-2026.01.01")
        r = self.region(ctx)
        r.vm.list_images.return_value.data = [
            SimpleNamespace(
                display_name=ctx.config["image"],
                lifecycle_state="AVAILABLE",
                compartment_id=None,
            )
        ]
        r.net.create_vcn.side_effect = ValueError("lost reply")
        r.net.delete_vcn.side_effect = self.deleted.append

        def owned(fn, **kwargs):
            if fn is r.net.list_vcns:
                return self.listing(
                    SimpleNamespace(id="vcn-1", lifecycle_state="AVAILABLE")
                )
            return []

        r.owned.side_effect = owned
        self.recover_network(ctx, "network", "vcn-1")

    def test_ec2_terminated_instance_without_vpc_id(self):
        ctx = self.context("aws-ec2", account="123456789012")
        ctx.save(creating=True, network="vpc-123", launch=True, pending="instance")
        vm = dict(InstanceId="i-1", ClientToken=ctx.name, State={"Name": "terminated"})

        def find(ctx, kind):
            return [vm] if kind == "instance" else []

        with (
            patch.object(island, "aws_find", side_effect=find),
            patch.object(
                island, "aws", return_value={"Account": ctx.config["account"]}
            ) as aws,
        ):
            island.remove(ctx)
        aws.assert_called_once_with(ctx, "get-caller-identity")
        self.assertEqual(ctx.state["vm"], vm["InstanceId"])
        self.assertEqual(ctx.state["remaining"]["live"], 0)

    def test_ec2_live_instance_without_vpc_id_is_not_terminated(self):
        ctx = self.context("aws-ec2", account="123456789012")
        ctx.save(creating=True, network="vpc-123", launch=True, vm="i-1")
        vm = dict(InstanceId="i-1", ClientToken=ctx.name, State={"Name": "running"})
        with (
            patch.object(island, "aws_find", return_value=[vm]),
            patch.object(
                island, "aws", return_value={"Account": ctx.config["account"]}
            ) as aws,
        ):
            with self.assertRaises(ValueError):
                island.remove(ctx)
        aws.assert_called_once_with(ctx, "get-caller-identity")
        self.assertNotIn("remaining", ctx.state)

    def test_oci_lost_capture_cannot_be_resolved_by_a_previous_capture(self):
        ctx = self.context("oci")
        r = self.region(ctx)
        ctx.save(creating=True, ad=r.ad, captures=["old"], pending="capture")
        old = SimpleNamespace(id="old", lifecycle_state="SUCCEEDED")
        r.owned.side_effect = lambda fn, **kw: (
            [old] if fn is r.vm.list_console_histories else []
        )
        with self.assertRaises(ValueError):
            island.remove(ctx)
        self.assertEqual(ctx.state["pending"], "capture")
        self.assertNotIn("remaining", ctx.state)
        r.vm.delete_console_history.assert_not_called()

    def test_oci_unresolved_capture_still_retires_the_known_vm(self):
        ctx = self.context("oci")
        r = self.region(ctx)
        ctx.save(creating=True, ad=r.ad, launch=True, vm="vm-1", pending="capture")
        vm = SimpleNamespace(id="vm-1", lifecycle_state="RUNNING")
        r.vm.list_boot_volume_attachments.return_value.data = [
            SimpleNamespace(boot_volume_id="disk-1")
        ]

        def owned(fn, **kwargs):
            if fn is r.vm.list_instances and not r.vm.terminate_instance.called:
                return [vm]
            return []

        r.owned.side_effect = owned
        with self.assertRaises(ValueError):
            island.remove(ctx)
        r.vm.terminate_instance.assert_called_once_with(
            vm.id,
            preserve_boot_volume=False,
            preserve_data_volumes_created_at_launch=False,
        )
        saved = Context.read(self.directory)
        self.assertEqual(saved.state["boot"], "disk-1")
        self.assertEqual(saved.state["pending"], "capture")
        self.assertNotIn("remaining", saved.state)

        history = SimpleNamespace(id="history-1", lifecycle_state="SUCCEEDED")
        r.owned.side_effect = lambda fn, **kw: (
            [history]
            if fn is r.vm.list_console_histories
            and not r.vm.delete_console_history.called
            else []
        )
        island.remove(saved)
        r.vm.delete_console_history.assert_called_once_with(history.id)
        r.vm.terminate_instance.assert_called_once()
        self.assertIsNone(saved.state["pending"])
        self.assertFalse(any(saved.state["remaining"].values()))

    def test_oci_known_boot_volume_prevents_confirmation_until_terminated(self):
        ctx = self.context("oci")
        r = self.region(ctx)
        ctx.save(creating=True, ad=r.ad, boot="disk-1")
        r.owned.return_value = []
        disk = SimpleNamespace(
            id="disk-1", display_name="boot", lifecycle_state="AVAILABLE"
        )
        r.all.return_value = [disk]
        with self.assertRaises(ValueError):
            island.remove(ctx)
        self.assertNotIn("remaining", ctx.state)
        disk.lifecycle_state = "TERMINATED"
        island.remove(ctx)
        self.assertEqual(ctx.state["remaining"]["boot"], 0)

    def test_gce_does_not_delete_a_replacement_network(self):
        ctx = self.context("gcp-compute", project="test-project", zone="us-west1-a")
        ctx.save(creating=True, requested="net", net="original")

        def find(ctx, key):
            if key == "net":
                return dict(id="replacement", description=ctx.name)
            return {}

        with (
            patch.object(gce, "_find", side_effect=find),
            patch.object(gce, "_call") as call,
        ):
            with self.assertRaises(ValueError):
                island.remove(ctx)
        call.assert_not_called()
        self.assertNotIn("remaining", ctx.state)

    def test_conflicting_markers_never_select_success(self):
        ctx = self.context("aws-ec2")
        marker = island.marker(ctx)
        for first, second in (("PASS", "FAIL"), ("FAIL", "PASS")):
            with self.subTest(first=first):
                with self.assertRaisesRegex(ValueError, "conflicting"):
                    island.observe(
                        ctx, f"{marker} {first}\r\n[serial] {marker} {second}\n"
                    )
                self.assertEqual(ctx.result, "unknown")
                self.assertNotIn("guest", ctx.state)
                self.assertNotIn("result_sha256", ctx.state)

    def test_only_matching_markers_count_and_duplicates_are_harmless(self):
        ctx = self.context("gcp-compute")
        marker = island.marker(ctx)
        other = marker.replace(ctx.name, "roplu-" + "c" * 16)
        self.assertFalse(island.observe(ctx, f"{other} PASS\n{marker} PASSING"))
        token = marker + " PASS"
        self.assertTrue(island.observe(ctx, f"{other} FAIL\n{token}\n{token}\n"))
        self.assertEqual(ctx.state["result_sha256"], digest(token.encode()))

    def test_failure_is_recorded(self):
        ctx = self.context("oci")
        token = island.marker(ctx) + " FAIL"
        with self.assertRaisesRegex(ValueError, "guest test failed"):
            island.observe(ctx, token)
        self.assertEqual(ctx.result, "failed")
        self.assertEqual(ctx.state["guest"], "FAIL")
        self.assertEqual(ctx.state["result_sha256"], digest(token.encode()))
