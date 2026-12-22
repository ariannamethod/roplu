"""Exercise OCI guest NAT and opt-in ephemeral IPv4 routes entirely offline."""

import tempfile
import unittest
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace as Item
from typing import Any
from unittest.mock import Mock, patch

from roplu.provisioning.drivers import oci as driver
from roplu.provisioning import profiles
from roplu.provisioning.core import Context, digest
from roplu.evidence.records import canonical

try:
    models: Any = import_module("oci.core.models")
except ModuleNotFoundError as exc:
    if exc.name != "oci":
        raise

    # The optional SDK is not installed in the normal offline test environment.
    class Models:
        def __getattr__(self, name):
            return Item

    models = Models()


class Rejected(Exception):
    status = 403


class InUse(Rejected):
    status = 409


class OutOfCapacity(Rejected):
    status = 500


class GuestOciTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(tmp) / ("roplu-" + "b" * 16)
        root.mkdir()
        (root / "init.sh").write_bytes(b"#!/bin/sh\nexit 0\n")
        config = dict(mode="guest-agent", image="Canonical-Ubuntu-24.04-2026.01.01")
        self.ctx = Context(
            "oci",
            root.name,
            config,
            root,
            root / "job.py",
            180,
            plan=dict(
                platform="oci",
                **profiles.resolve("oci", config),
                kind="python",
                timeout=180,
                config_sha256=digest(canonical(config)),
            ),
        )
        self.enterContext(patch.object(driver.time, "sleep"))
        r = self.r = Mock()
        self.enterContext(patch.object(driver, "Region", return_value=r))
        r.models = models
        r.sdk.exceptions.ServiceError = Rejected
        r.cid = "tenant"
        r.ad = "AD-1"
        r.name = root.name
        r.params = dict(
            compartment_id=r.cid,
            display_name=r.name,
            freeform_tags={"RopluTrial": r.name},
        )
        r.vm.list_images.return_value.data = [
            Item(
                id="os",
                display_name=config["image"],
                lifecycle_state="AVAILABLE",
                compartment_id=None,
            )
        ]
        r.vm.list_boot_volume_attachments.return_value.data = []
        r.all.return_value = []
        net = r.net
        self.vcn = Item(
            id="vcn",
            lifecycle_state="AVAILABLE",
            default_route_table_id="table",
            default_dhcp_options_id="dhcp",
            default_security_list_id="security",
            **r.params,
        )
        self.sub = Item(
            id="subnet",
            lifecycle_state="AVAILABLE",
            vcn_id="vcn",
            prohibit_public_ip_on_vnic=True,
            route_table_id="table",
            security_list_ids=["security"],
            dhcp_options_id="dhcp",
        )
        self.nat = Item(
            id="gateway",
            vcn_id="vcn",
            lifecycle_state="AVAILABLE",
            block_traffic=False,
            **r.params,
        )
        self.internet = Item(
            id="internet",
            vcn_id="vcn",
            lifecycle_state="AVAILABLE",
            is_enabled=True,
            **r.params,
        )
        self.route = Item(
            id="table", vcn_id="vcn", lifecycle_state="AVAILABLE", route_rules=[]
        )
        net.get_vcn.return_value.data = self.vcn
        net.get_subnet.return_value.data = self.sub
        net.get_nat_gateway.return_value.data = self.nat
        net.get_internet_gateway.return_value.data = self.internet
        net.get_route_table.return_value = Item(
            data=self.route, headers={"etag": "revision"}
        )
        net.get_security_list.return_value = Item(
            data=Item(id="security", vcn_id="vcn"), headers={"etag": "security-version"}
        )
        net.get_dhcp_options.return_value.data.options = [
            Item(server_type="VcnLocalPlusInternet")
        ]
        self.resources = {}
        self.events = []
        self.hide_nat = 0
        self.hide_vm = 0
        self.drop = None

        def create(listing, obj):
            def request(details, *, opc_retry_token):
                self.assertTrue(opc_retry_token.startswith(r.name + "-"))
                self.resources[listing] = [obj]
                if obj.id == self.drop:
                    raise TimeoutError
                return Item(data=obj)

            return request

        def owned(fn, **kwargs):
            if fn is net.list_nat_gateways and self.hide_nat:
                self.hide_nat -= 1
                return []
            if fn is r.vm.list_instances and self.hide_vm:
                self.hide_vm -= 1
                return []
            return self.resources.get(fn, [])

        def retire(listing):
            def delete(identity, **kw):
                self.assertEqual(self.resources[listing][0].id, identity)
                if identity == "subnet" and r.vm.list_instances in self.resources:
                    raise InUse
                if identity == "vcn" and len(self.resources) > 1:
                    raise InUse
                if identity in ("gateway", "internet"):
                    self.assertEqual(self.route.route_rules, [])
                self.events.append(identity)
                del self.resources[listing]
                if self.drop == "delete-" + identity:
                    raise TimeoutError

            return delete

        def update(identity, details, *, if_match):
            self.assertEqual((identity, if_match), ("table", "revision"))
            self.route.route_rules = details.route_rules
            self.events.append("route" if details.route_rules else "unroute")
            if self.events[-1] == self.drop:
                raise TimeoutError

        def security(identity, details, *, if_match):
            self.assertEqual((identity, if_match), ("security", "security-version"))
            target = net.get_security_list.return_value.data
            target.ingress_security_rules = details.ingress_security_rules
            target.egress_security_rules = details.egress_security_rules

        net.update_security_list.side_effect = security
        net.update_route_table.side_effect = update
        r.owned.side_effect = owned
        net.create_vcn.side_effect = create(net.list_vcns, self.vcn)
        net.create_subnet.side_effect = create(net.list_subnets, self.sub)
        net.create_nat_gateway.side_effect = create(net.list_nat_gateways, self.nat)
        net.create_internet_gateway.side_effect = create(
            net.list_internet_gateways, self.internet
        )
        r.vm.launch_instance.side_effect = create(
            r.vm.list_instances, Item(id="vm", lifecycle_state="RUNNING")
        )
        net.delete_vcn.side_effect = retire(net.list_vcns)
        net.delete_subnet.side_effect = retire(net.list_subnets)
        net.delete_nat_gateway.side_effect = retire(net.list_nat_gateways)
        net.delete_internet_gateway.side_effect = retire(net.list_internet_gateways)
        r.vm.terminate_instance.side_effect = retire(r.vm.list_instances)

    def enable_ephemeral(self):
        self.ctx.config["address"] = "ephemeral-ipv4"
        self.ctx.plan["config_sha256"] = digest(canonical(self.ctx.config))
        self.sub.prohibit_public_ip_on_vnic = False

    def retire(self):
        current = Context.read(self.ctx.directory)
        driver.remove(current)
        key = "gateway" if self.ctx.config.get("address") == "ephemeral-ipv4" else "nat"
        self.assertEqual(
            current.state["remaining"],
            dict(live=0, boot=0, history=0, subnet=0, network=0, **{key: 0}),
        )
        self.assertEqual(self.resources, {})
        self.assertEqual(self.route.route_rules, [])
        driver.remove(Context.read(self.ctx.directory))

    def check_dns_and_https(self, *, public, gateway):
        net = self.r.net
        self.assertRegex(
            net.create_vcn.call_args.args[0].dns_label, r"^[a-z][a-z0-9]{0,14}$"
        )
        self.assertEqual(
            self.r.vm.list_images.call_args.kwargs["operating_system"],
            "Canonical Ubuntu",
        )
        self.assertEqual(
            self.r.vm.launch_instance.call_args.args[0].shape, "VM.Standard.E2.1.Micro"
        )
        subnet = net.create_subnet.call_args.args[0]
        self.assertIs(subnet.prohibit_public_ip_on_vnic, not public)
        self.assertTrue(subnet.dns_label)
        nic = self.r.vm.launch_instance.call_args.args[0].create_vnic_details
        self.assertIs(nic.assign_public_ip, public)
        self.assertTrue(nic.assign_private_dns_record and nic.hostname_label)
        details = net.update_security_list.call_args.args[1]
        self.assertEqual(details.ingress_security_rules, [])
        (tls,) = details.egress_security_rules
        self.assertEqual(tls.destination, "0.0.0.0/0")
        self.assertIs(tls.is_stateless, False)
        ports = tls.tcp_options.destination_port_range
        self.assertEqual((tls.protocol, ports.min, ports.max), ("6", 443, 443))
        (rule,) = self.route.route_rules
        self.assertEqual(
            (rule.destination, rule.network_entity_id), ("0.0.0.0/0", gateway)
        )

    def test_guest_private_dns_https_and_ordered_retirement(self):
        driver.provision(self.ctx)
        self.check_dns_and_https(public=False, gateway=self.nat.id)
        self.retire()
        self.r.net.create_internet_gateway.assert_not_called()
        self.r.net.delete_internet_gateway.assert_not_called()
        self.assertEqual(
            self.events, ["route", "vm", "unroute", "gateway", "subnet", "vcn"]
        )

    def test_ephemeral_ipv4_uses_only_internet_gateway_and_retires_in_order(self):
        self.enable_ephemeral()
        driver.provision(self.ctx)
        net = self.r.net
        net.create_internet_gateway.assert_called_once()
        details = net.create_internet_gateway.call_args.args[0]
        self.assertEqual(details.vcn_id, self.vcn.id)
        self.assertTrue(details.is_enabled)
        self.assertEqual(details.freeform_tags, self.r.params["freeform_tags"])
        self.check_dns_and_https(public=True, gateway=self.internet.id)
        self.retire()
        net.create_nat_gateway.assert_not_called()
        net.delete_nat_gateway.assert_not_called()
        net.delete_internet_gateway.assert_called_once_with(self.internet.id)
        self.assertEqual(
            self.events, ["route", "vm", "unroute", "internet", "subnet", "vcn"]
        )

    def test_ephemeral_rejected_gateway_does_not_launch_or_change_modes(self):
        self.enable_ephemeral()
        self.r.net.create_internet_gateway.side_effect = Rejected()
        with self.assertRaises(Rejected):
            driver.provision(self.ctx)
        self.retire()
        self.r.net.create_nat_gateway.assert_not_called()
        self.r.vm.launch_instance.assert_not_called()
        self.assertEqual(self.events, ["subnet", "vcn"])

    def test_ephemeral_lost_gateway_reply_recovers_only_own_gateway(self):
        self.enable_ephemeral()
        self.drop = self.internet.id
        with self.assertRaises(TimeoutError):
            driver.provision(self.ctx)
        self.retire()
        self.r.net.create_nat_gateway.assert_not_called()
        self.r.vm.launch_instance.assert_not_called()
        self.assertEqual(self.events, ["internet", "subnet", "vcn"])

    def test_ephemeral_lost_route_reply_unroutes_before_gateway_delete(self):
        self.enable_ephemeral()
        self.drop = "route"
        with self.assertRaises(TimeoutError):
            driver.provision(self.ctx)
        self.retire()
        self.r.vm.launch_instance.assert_not_called()
        self.assertEqual(self.events, ["route", "unroute", "internet", "subnet", "vcn"])

    def test_ephemeral_lost_delete_reply_requires_fresh_absence_check(self):
        self.enable_ephemeral()
        driver.provision(self.ctx)
        self.drop = "delete-internet"
        with self.assertRaises(TimeoutError):
            driver.remove(self.ctx)
        journal = Context.read(self.ctx.directory)
        self.assertTrue(journal.state["gateway_delete_requested"])
        self.assertNotIn("remaining", journal.state)
        self.r.owned.reset_mock()
        self.retire()
        self.r.owned.assert_any_call(self.r.net.list_internet_gateways, vcn_id="vcn")
        self.r.owned.assert_any_call(self.r.net.list_internet_gateways)
        self.r.net.delete_internet_gateway.assert_called_once_with(self.internet.id)
        self.assertEqual(
            self.events, ["route", "vm", "unroute", "internet", "subnet", "vcn"]
        )

    def test_ephemeral_disabled_gateway_blocks_launch_and_is_removed(self):
        self.enable_ephemeral()
        self.internet.is_enabled = False
        with self.assertRaises(ValueError):
            driver.provision(self.ctx)
        self.retire()
        self.r.vm.launch_instance.assert_not_called()
        self.assertEqual(self.events, ["internet", "subnet", "vcn"])

    def test_legacy_job_does_not_touch_nat_or_routes(self):
        self.ctx.config["mode"] = "isolated-python"
        driver.provision(self.ctx)
        driver.remove(self.ctx)
        self.assertNotIn("nat", self.ctx.state["remaining"])
        self.assertNotIn("gateway", self.ctx.state["remaining"])
        self.r.net.create_internet_gateway.assert_not_called()
        self.r.net.create_nat_gateway.assert_not_called()
        self.r.net.update_route_table.assert_not_called()
        self.r.net.update_security_list.assert_not_called()
        self.assertEqual(self.events, ["vm", "subnet", "vcn"])

    def test_ambiguous_nat_create_waits_for_recovery(self):
        self.drop = "gateway"
        with self.assertRaises(TimeoutError):
            driver.provision(self.ctx)
        self.hide_nat = 62
        with self.assertRaises(ValueError):
            driver.remove(self.ctx)
        self.assertNotIn("remaining", self.ctx.state)
        self.assertEqual(self.ctx.state["pending"], "nat")
        self.retire()
        self.assertEqual(self.events, ["gateway", "subnet", "vcn"])
        self.r.vm.launch_instance.assert_not_called()

    def test_rejected_nat_leaves_no_network(self):
        self.r.net.create_nat_gateway.side_effect = Rejected()
        with self.assertRaises(Rejected):
            driver.provision(self.ctx)
        self.retire()
        self.r.net.create_internet_gateway.assert_not_called()
        self.r.vm.launch_instance.assert_not_called()
        self.assertEqual(self.events, ["subnet", "vcn"])

    def test_nat_quota_exhaustion_never_switches_to_public_address(self):
        class QuotaExceeded(Rejected):
            status = 400
            code = "LimitExceeded"

        self.r.net.create_nat_gateway.side_effect = QuotaExceeded()
        with self.assertRaises(Rejected):
            driver.provision(self.ctx)
        self.retire()
        self.assertNotIn("address", self.ctx.config)
        self.r.net.create_internet_gateway.assert_not_called()
        self.r.vm.launch_instance.assert_not_called()
        self.assertEqual(self.events, ["subnet", "vcn"])

    def test_lost_route_update_still_removes_route_and_nat(self):
        self.drop = "route"
        with self.assertRaises(TimeoutError):
            driver.provision(self.ctx)
        self.retire()
        self.assertEqual(self.events, ["route", "unroute", "gateway", "subnet", "vcn"])

    def test_restart_after_gateway_delete_reply_was_lost(self):
        driver.provision(self.ctx)
        self.drop = "delete-gateway"
        with self.assertRaises(TimeoutError):
            driver.remove(self.ctx)
        self.assertNotIn("remaining", self.ctx.state)
        self.retire()
        self.assertEqual(self.events.count("gateway"), 1)

    def test_unverified_dns_blocks_launch(self):
        self.r.net.get_dhcp_options.return_value.data.options = []
        with self.assertRaises(ValueError):
            driver.provision(self.ctx)
        self.r.net.create_nat_gateway.assert_not_called()
        self.r.vm.launch_instance.assert_not_called()
        self.retire()

    def test_replacement_route_is_never_overwritten(self):
        driver.provision(self.ctx)
        self.route.route_rules[0].network_entity_id = "other"
        with self.assertRaises(ValueError):
            driver.remove(self.ctx)
        self.assertEqual(self.events, ["route", "vm"])
        self.assertNotIn("remaining", self.ctx.state)

    def test_rejected_vm_retires_already_provisioned_nat(self):
        self.r.vm.launch_instance.side_effect = Rejected()
        with self.assertRaises(Rejected):
            driver.provision(self.ctx)
        self.retire()
        self.assertEqual(self.events, ["route", "unroute", "gateway", "subnet", "vcn"])

    def test_lost_vm_reply_recovers_and_retires_all_resources(self):
        self.drop = "vm"
        with self.assertRaises(TimeoutError):
            driver.provision(self.ctx)
        self.retire()
        self.assertEqual(
            self.events, ["route", "vm", "unroute", "gateway", "subnet", "vcn"]
        )

    def test_vm_refused_for_lack_of_capacity_leaves_no_network(self):
        self.r.vm.launch_instance.side_effect = OutOfCapacity()
        with self.assertRaises(OutOfCapacity):
            driver.provision(self.ctx)
        self.retire()
        self.assertEqual(self.events, ["route", "unroute", "gateway", "subnet", "vcn"])

    def test_vm_refused_in_isolated_mode_leaves_no_network(self):
        self.ctx.config["mode"] = "isolated-python"
        self.r.vm.launch_instance.side_effect = Rejected()
        with self.assertRaises(Rejected):
            driver.provision(self.ctx)
        driver.remove(self.ctx)
        self.assertEqual(self.events, ["subnet", "vcn"])
        self.assertIsNone(self.ctx.state["pending"])
        self.assertFalse(any(self.ctx.state["remaining"].values()))

    def test_refused_subnet_leaves_no_network(self):
        self.r.net.create_subnet.side_effect = OutOfCapacity()
        with self.assertRaises(OutOfCapacity):
            driver.provision(self.ctx)
        self.retire()
        self.assertEqual(self.events, ["vcn"])

    def test_vm_listed_late_is_terminated_before_its_network_goes(self):
        self.drop = "vm"
        with self.assertRaises(TimeoutError):
            driver.provision(self.ctx)
        self.hide_vm = 8
        self.retire()
        self.assertEqual(
            self.events, ["route", "unroute", "gateway", "vm", "subnet", "vcn"]
        )
