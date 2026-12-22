"""OCI one-shot instance via the optional official Python SDK."""

import base64
import importlib
import time
from typing import Any
from roplu.provisioning.core import Context
from roplu.provisioning.drivers.island import need, observe


class Region:
    def __init__(self, ctx: Context):
        sdk = importlib.import_module("oci")
        cfg = sdk.config.from_file()
        self.cid = cfg["tenancy"]
        need(
            cfg["region"] == ctx.config["region"] and self.cid == ctx.config["tenancy"]
        )
        self.models = sdk.core.models
        self.name = ctx.name
        self.tags = {"RopluTrial": self.name}
        self.params = dict(
            display_name=self.name, compartment_id=self.cid, freeform_tags=self.tags
        )
        opts = dict(timeout=(8, 30), retry_strategy=sdk.retry.NoneRetryStrategy())
        self.vm = sdk.core.ComputeClient(cfg, **opts)
        self.net = sdk.core.VirtualNetworkClient(cfg, **opts)
        self.disk = sdk.core.BlockstorageClient(cfg, **opts)
        domains = (
            sdk.identity.IdentityClient(cfg, **opts)
            .list_availability_domains(self.cid)
            .data
        )
        self.ad = ctx.state.get("ad", domains[0].name)
        need(self.ad in {d.name for d in domains})
        self.sdk = sdk

    def all(self, fn: Any, **kw: Any) -> list[Any]:
        return self.sdk.pagination.list_call_get_all_results(
            fn, compartment_id=self.cid, **kw
        ).data

    def owned(self, fn: Any, **kw: Any) -> list[Any]:
        return [
            obj
            for obj in self.all(fn, **kw)
            if obj.freeform_tags.get("RopluTrial") == self.name
            and obj.display_name == self.name
            and obj.lifecycle_state not in ("DELETED", "TERMINATED")
        ]

    def available(self, fn: Any, identity: str) -> None:
        for _ in range(15):
            if fn(identity).data.lifecycle_state == "AVAILABLE":
                return
            time.sleep(2)
        raise ValueError("network not ready")


def _trial_vcn(ctx: Context, r: Region) -> Any:
    vcn = r.net.get_vcn(ctx.state["network"]).data
    need(
        vcn.id == ctx.state["network"]
        and vcn.compartment_id == r.cid
        and vcn.display_name == r.name
        and vcn.freeform_tags.get("RopluTrial") == r.name
    )
    return vcn


def _gateway(ctx: Context) -> str:
    # An internet gateway must be explicitly selected in a fresh reviewed plan.
    if (
        ctx.config.get("mode") == "guest-agent"
        and ctx.config.get("address") == "ephemeral-ipv4"
    ):
        return "gateway"
    return "nat"


def _routes(ctx: Context, r: Region) -> Any:
    vcn = _trial_vcn(ctx, r)
    need(vcn.default_route_table_id == ctx.state[_gateway(ctx) + "_table"])
    response = r.net.get_route_table(vcn.default_route_table_id)
    table = response.data
    need(table.id == vcn.default_route_table_id and table.vcn_id == vcn.id)
    if table.route_rules:
        (rule,) = table.route_rules
        need(
            rule.destination == "0.0.0.0/0"
            and rule.destination_type == "CIDR_BLOCK"
            and rule.network_entity_id == ctx.state.get(_gateway(ctx))
            and rule.description == r.name
        )
    return response


def _add_gateway(ctx: Context, r: Region) -> None:
    """Only the new trial VCN can receive a temporary outbound HTTPS route."""
    vcn = _trial_vcn(ctx, r)
    key = _gateway(ctx)
    public = key == "gateway"
    subnet = r.net.get_subnet(ctx.state["subnet"]).data
    need(
        subnet.vcn_id == vcn.id
        and subnet.prohibit_public_ip_on_vnic is (not public)
        and subnet.route_table_id == vcn.default_route_table_id
        and subnet.security_list_ids == [vcn.default_security_list_id]
        and subnet.dhcp_options_id == vcn.default_dhcp_options_id
    )
    dhcp = r.net.get_dhcp_options(subnet.dhcp_options_id).data
    need(
        any(
            getattr(o, "server_type", None) == "VcnLocalPlusInternet"
            for o in dhcp.options
        )
    )
    security = r.net.get_security_list(vcn.default_security_list_id)
    need(
        security.data.vcn_id == vcn.id
        and security.data.id == vcn.default_security_list_id
    )
    tls = r.models.EgressSecurityRule(
        protocol="6",
        destination="0.0.0.0/0",
        is_stateless=False,
        tcp_options=r.models.TcpOptions(
            destination_port_range=r.models.PortRange(min=443, max=443)
        ),
    )
    # OCI's link-local resolver and metadata traffic are handled independently.
    r.net.update_security_list(
        vcn.default_security_list_id,
        r.models.UpdateSecurityListDetails(
            ingress_security_rules=[], egress_security_rules=[tls]
        ),
        if_match=security.headers["etag"],
    )
    r.available(r.net.get_security_list, vcn.default_security_list_id)
    applied = r.net.get_security_list(vcn.default_security_list_id).data
    (rule,) = applied.egress_security_rules
    ports = rule.tcp_options.destination_port_range
    need(
        applied.ingress_security_rules == []
        and rule.protocol == "6"
        and rule.destination == "0.0.0.0/0"
        and ports.min == ports.max == 443
    )
    ctx.save(**{key + "_table": vcn.default_route_table_id})
    table = _routes(ctx, r)
    need(table.data.route_rules == [])
    if public:
        create = r.net.create_internet_gateway
        get = r.net.get_internet_gateway
        params = r.models.CreateInternetGatewayDetails(
            **r.params, vcn_id=vcn.id, is_enabled=True
        )
    else:
        create = r.net.create_nat_gateway
        get = r.net.get_nat_gateway
        params = r.models.CreateNatGatewayDetails(
            **r.params, vcn_id=vcn.id, block_traffic=False
        )
    ctx.save(pending=key)
    try:
        gw = create(params, opc_retry_token=r.name + "-" + key).data
    except r.sdk.exceptions.ServiceError as exc:
        # Only a definite refusal rules out a lost successful creation.
        if exc.status in (400, 401, 403, 404):
            ctx.save(pending=None)
        raise
    ctx.save(pending=None, **{key: gw.id})
    r.available(get, gw.id)
    gateway = get(gw.id).data
    need(
        gateway.id == gw.id
        and gateway.vcn_id == vcn.id
        and gateway.display_name == r.name
        and gateway.freeform_tags.get("RopluTrial") == r.name
        and (gateway.is_enabled is True if public else gateway.block_traffic is False)
    )
    rule = r.models.RouteRule(
        destination="0.0.0.0/0",
        destination_type="CIDR_BLOCK",
        network_entity_id=gw.id,
        description=r.name,
    )
    r.net.update_route_table(
        table.data.id,
        r.models.UpdateRouteTableDetails(route_rules=[rule]),
        if_match=table.headers["etag"],
    )
    r.available(r.net.get_route_table, table.data.id)
    need(_routes(ctx, r).data.route_rules)


def _remove_gateway(ctx: Context, r: Region) -> bool:
    """Remove the exact route before deleting its gateway, even after a dropped reply."""
    key = _gateway(ctx)
    if ctx.state.get(key + "_retired") or not ctx.state.get(key + "_table"):
        return True
    listing = (
        r.net.list_internet_gateways if key == "gateway" else r.net.list_nat_gateways
    )
    gateways = r.owned(listing, vcn_id=ctx.state["network"])
    if not gateways:
        if ctx.state.get("pending") == key or (
            ctx.state.get(_gateway(ctx))
            and not ctx.state.get(key + "_delete_requested")
        ):
            return False
        ctx.save(**{key + "_retired": True})
        return True
    (gw,) = gateways
    need(gw.vcn_id == ctx.state["network"] and gw.id == ctx.state.get(key, gw.id))
    if ctx.state.get("pending") == key:
        ctx.save(pending=None, **{key: gw.id})
    need(ctx.state.get(key) == gw.id)
    if gw.lifecycle_state != "AVAILABLE":
        return False
    table = _routes(ctx, r)
    if table.data.route_rules:
        r.net.update_route_table(
            table.data.id,
            r.models.UpdateRouteTableDetails(route_rules=[]),
            if_match=table.headers["etag"],
        )
        return False
    if table.data.lifecycle_state == "AVAILABLE":
        ctx.save(**{key + "_delete_requested": True})
        if key == "gateway":
            r.net.delete_internet_gateway(gw.id)
        else:
            r.net.delete_nat_gateway(gw.id)
    return False


def provision(ctx: Context) -> None:
    vm = ctx.plan["vm"]
    r = Region(ctx)
    guest = ctx.config.get("mode") == "guest-agent"
    shape = vm["machine"]
    (image,) = [
        i
        for i in r.vm.list_images(
            r.cid, shape=shape, operating_system=vm["os"], limit=60
        ).data
        if i.display_name == vm["image"]
        and i.lifecycle_state == "AVAILABLE"
        and i.compartment_id is None
    ]
    need(not r.owned(r.net.list_vcns) and not r.owned(r.vm.list_instances))
    ctx.save(creating=True, ad=r.ad, pending="network")
    net = r.net.create_vcn(
        r.models.CreateVcnDetails(
            **r.params,
            cidr_block=vm["network_cidr"],
            **({"dns_label": "r" + ctx.name[-14:]} if guest else {}),
        ),
        opc_retry_token=r.name + "-net",
    ).data
    ctx.save(network=net.id, pending=None)
    r.available(r.net.get_vcn, net.id)
    ctx.save(pending="subnet")
    sub = r.net.create_subnet(
        r.models.CreateSubnetDetails(
            **r.params,
            vcn_id=net.id,
            cidr_block=vm["subnet_cidr"],
            prohibit_public_ip_on_vnic=_gateway(ctx) != "gateway",
            **({"dns_label": "guest"} if guest else {}),
        ),
        opc_retry_token=r.name + "-sub",
    ).data
    ctx.save(subnet=sub.id, pending=None)
    r.available(r.net.get_subnet, sub.id)
    if guest:
        _add_gateway(ctx, r)
    data = r.models.LaunchInstanceDetails(
        **r.params,
        shape=shape,
        availability_domain=r.ad,
        create_vnic_details=r.models.CreateVnicDetails(
            subnet_id=sub.id,
            assign_public_ip=_gateway(ctx) == "gateway",
            assign_private_dns_record=guest,
            **({"hostname_label": "agent"} if guest else {}),
        ),
        source_details=r.models.InstanceSourceViaImageDetails(
            image_id=image.id,
            boot_volume_size_in_gbs=vm["disk_gb"],
            boot_volume_vpus_per_gb=vm["vpus_per_gb"],
        ),
        metadata={
            "user_data": base64.b64encode(
                (ctx.directory / "init.sh").read_bytes()
            ).decode()
        },
        agent_config=r.models.LaunchInstanceAgentConfigDetails(
            is_monitoring_disabled=True,
            is_management_disabled=True,
            are_all_plugins_disabled=True,
        ),
    )
    ctx.save(launch=True, pending="vm")
    try:
        vm = r.vm.launch_instance(data, opc_retry_token=r.name + "-launch").data
    except r.sdk.exceptions.ServiceError as exc:
        if guest and exc.status in (400, 401, 403, 404):
            ctx.save(launch=False, pending=None)
        raise
    ctx.save(vm=vm.id, pending=None)


def execute(ctx: Context) -> None:
    r = Region(ctx)
    vm = ctx.state["vm"]
    deadline = time.monotonic() + ctx.timeout
    while time.monotonic() < deadline:
        guest = r.vm.get_instance(vm).data
        need(guest.freeform_tags.get("RopluTrial") == ctx.name)
        if guest.lifecycle_state != "RUNNING":
            time.sleep(5)
            continue
        disks = r.vm.list_boot_volume_attachments(r.ad, r.cid, instance_id=vm).data
        need(len(disks) == 1)
        ctx.save(boot=disks[0].boot_volume_id)
        time.sleep(38)
        ctx.save(pending="capture")
        h = r.vm.capture_console_history(
            r.models.CaptureConsoleHistoryDetails(
                instance_id=vm, display_name=r.name, freeform_tags=r.tags
            )
        ).data
        ctx.save(pending=None, captures=ctx.state.get("captures", []) + [h.id])
        for _ in range(12):
            if r.vm.get_console_history(h.id).data.lifecycle_state == "SUCCEEDED":
                break
            time.sleep(2)
        payload = r.vm.get_console_history_content(h.id, offset=0, length=1048576).data
        if observe(ctx, getattr(payload, "content", payload).decode(errors="replace")):
            return
    raise ValueError("no test marker")


def remove(ctx: Context) -> None:
    r = Region(ctx)
    need(r.ad == ctx.state["ad"])
    guest = ctx.config.get("mode") == "guest-agent"
    for n in range(60):
        try:
            pending = ctx.state.get("pending")
            if (
                pending
                and pending != "capture"
                and not (guest and pending == _gateway(ctx))
            ):
                fn = {
                    "network": r.net.list_vcns,
                    "subnet": r.net.list_subnets,
                    "vm": r.vm.list_instances,
                }[pending]
                found = [
                    obj
                    for obj in r.owned(fn)
                    if obj.id not in ctx.state.get("captures", [])
                ]
                if not found and (n < 6 or pending == "network"):
                    if guest and pending == "vm":
                        _remove_gateway(ctx, r)
                    time.sleep(4)
                    continue
                # A refused create is never listed. OCI keeps a subnet that holds an
                # instance and a VCN that holds a subnet, so removing both proves
                # that nothing was left behind.
                if found:
                    need(len(found) == 1)
                    ctx.save(pending=None, **{pending: found[0].id})
            instances = r.owned(r.vm.list_instances, display_name=r.name)
            if not instances and ctx.state.get("launch") and n < 4:
                time.sleep(4)
                continue
            for vm in instances:
                need(vm.id == ctx.state.get("vm", vm.id))
                for link in r.vm.list_boot_volume_attachments(
                    r.ad, r.cid, instance_id=vm.id
                ).data:
                    ctx.save(boot=link.boot_volume_id)
                if vm.lifecycle_state != "TERMINATING":
                    r.vm.terminate_instance(
                        vm.id,
                        preserve_boot_volume=False,
                        preserve_data_volumes_created_at_launch=False,
                    )
            if instances:
                time.sleep(5)
                continue
            if guest and not _remove_gateway(ctx, r):
                time.sleep(4)
                continue
            # A dropped console response must never strand billable compute.
            if pending == "capture":
                recovered = [
                    item
                    for item in r.owned(r.vm.list_console_histories)
                    if item.id not in ctx.state.get("captures", [])
                ]
                if not recovered:
                    time.sleep(4)
                    continue
                need(len(recovered) == 1)
                ctx.save(pending=None, capture=recovered[0].id)
            for fn, delete in [
                (r.vm.list_console_histories, r.vm.delete_console_history),
                (r.net.list_subnets, r.net.delete_subnet),
                (r.net.list_vcns, r.net.delete_vcn),
            ]:
                items = r.owned(fn)
                for item in items:
                    if item.lifecycle_state not in ("TERMINATING", "DELETING"):
                        delete(item.id)
                if items:
                    break
            else:
                boot = r.all(r.disk.list_boot_volumes, availability_domain=r.ad)
                if not any(
                    (d.id == ctx.state.get("boot") or r.name in d.display_name)
                    and d.lifecycle_state != "TERMINATED"
                    for d in boot
                ):
                    remaining = dict(live=0, boot=0, history=0, network=0, subnet=0)
                    if guest:
                        key = _gateway(ctx)
                        listing = (
                            r.net.list_internet_gateways
                            if key == "gateway"
                            else r.net.list_nat_gateways
                        )
                        need(not r.owned(listing))
                        remaining[key] = 0
                    ctx.save(pending=None, remaining=remaining)
                    return
        except r.sdk.exceptions.ServiceError as exc:
            if exc.status not in (404, 409, 500, 503):
                raise
        time.sleep(5)
    raise ValueError("OCI cleanup pending")
