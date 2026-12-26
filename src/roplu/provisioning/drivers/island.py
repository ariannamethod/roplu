"""A reviewed Python test in a private, disposable VM with serial evidence."""

import base64
import json
import re
import time
from typing import Any
from roplu.provisioning.core import Context, digest, write
from roplu.provisioning import (
    output as provider_output,
    guest as provider_guest,
    profiles,
)

SUPPORTED = ("aws-ec2", "gcp-compute", "oci")


def need(condition: Any) -> None:
    if not condition:
        raise ValueError("private VM identity, result or cleanup unconfirmed")


def validate(ctx: Context) -> None:
    need(profiles.matches(ctx.plan, ctx.config))
    cfg = dict(ctx.config)
    cfg.pop("vm", None)
    if "output" in cfg:
        need(cfg.pop("output") == "json")
    need(
        cfg.get("mode") in ("isolated-python", provider_guest.MODE)
        and ctx.platform in SUPPORTED
    )
    if cfg.get("mode") == provider_guest.MODE:
        need(ctx.config.get("output") == "json" and 510 <= ctx.timeout <= 600)
        need(
            ctx.plan.get("agent")
            == provider_guest.profile(ctx.platform, cfg.get("address"))
            and ctx.plan["kind"] == "mission"
        )
        provider_guest.mission(ctx.test.read_bytes())
        provider_guest.script(ctx, marker(ctx))
    need(90 <= ctx.timeout <= 600 and ctx.test.stat().st_size <= 9000)
    if ctx.platform == "aws-ec2":
        need(set(cfg) == {"mode", "account", "region", "image"})
        need(re.fullmatch("[0-9]{12}", cfg["account"]))
    elif ctx.platform == "gcp-compute":
        need(set(cfg) == {"mode", "project", "zone", "image"})
        need(
            re.fullmatch("[a-z][a-z0-9-]{4,28}[a-z0-9]", cfg["project"])
            and re.fullmatch("[a-z]+-[a-z]+[1-9]-[a-z]", cfg["zone"])
        )
    else:
        if "address" in cfg:
            need(
                cfg["mode"] == provider_guest.MODE
                and cfg.pop("address") == "ephemeral-ipv4"
            )
        need(set(cfg) == {"mode", "tenancy", "region", "image"})
        need(
            re.fullmatch("ocid1.tenancy.oc1[.][.][a-z0-9]+", cfg["tenancy"])
            and re.fullmatch("[a-z]{2}-[a-z]+-[1-9]", cfg["region"])
        )


def marker(ctx: Context) -> str:
    return "RP1 " + ctx.name + " " + digest(ctx.test.read_bytes())


def script(ctx: Context) -> bytes:
    """Exit status and optional bounded JSON are visible to the provider."""
    if ctx.config.get("mode") == provider_guest.MODE:
        return provider_guest.script(ctx, marker(ctx))
    data = base64.b64encode(ctx.test.read_bytes()).decode("ascii")
    report = ctx.config.get("output") == "json"
    dest = "output" if report else "/dev/null"
    emit = provider_output.emit(marker(ctx)) if report else ""
    shutdown = (
        "trap 'sync; sleep 150; systemctl poweroff' EXIT"
        if ctx.platform == "aws-ec2"
        else ""
    )
    header = "#cloud-boothook\n" if ctx.platform == "oci" else ""
    return (
        header
        + f"""#!/bin/sh
set -eu
umask 077
{shutdown}
mkdir /run/{ctx.name} || exit 0
printf '%s' '{data}' | base64 -d >/run/{ctx.name}/test.py
cd /run/{ctx.name}
test "$(sha256sum test.py | cut -d' ' -f1)" = "{digest(ctx.test.read_bytes())}"
ulimit -c 0
ulimit -f 128
ulimit -t 25
if timeout -k 3 30 runuser -u nobody -- env -i PATH=/usr/bin:/bin /usr/bin/python3 -I -B - <test.py >{dest} 2>/dev/null; then
  status=PASS
else
  status=FAIL
fi
{emit}printf '%s %s\\n' '{marker(ctx)}' "$status" >/dev/ttyS0
"""
    ).encode()


def observe(ctx: Context, console: str) -> bool:
    prefix = marker(ctx) + " "
    lines = {line.strip() for line in console.splitlines()}
    outcomes = [
        s for s in ("PASS", "FAIL") if any(line.endswith(prefix + s) for line in lines)
    ]
    if not outcomes:
        return False
    if len(outcomes) != 1:
        raise ValueError("conflicting guest results")
    outcome = outcomes[0]
    if outcome == "PASS" and ctx.config.get("output") == "json":
        if not provider_output.receive(ctx, console, marker(ctx)):
            return False
    if ctx.config.get("mode") == provider_guest.MODE:
        step = re.compile(
            re.escape(prefix) + r"STEP (download|inference)(?: (4[1-8]|5[1-9]))?$"
        )
        details = {m.groups() for line in lines if (m := step.search(line))}
        if len(details) == 1:
            phase, code = details.pop()
            if code and outcome == "FAIL":
                ctx.save(guest_step=phase, guest_code=int(code))
            elif not code:
                ctx.save(guest_step=phase)
        if outcome == "PASS":
            provider_guest.verify(ctx, provider_output.verified(ctx))
    ctx.save(result_sha256=digest((prefix + outcome).encode()), guest=outcome)
    if outcome != "PASS":
        ctx.result = "failed"
        raise ValueError("guest test failed")
    return True


def aws(ctx: Context, op: str, *args: str) -> dict:
    awscli = [
        "aws",
        "--region",
        ctx.config["region"],
        "--output",
        "json",
        "sts" if op == "get-caller-identity" else "ec2",
        op,
    ]
    return json.loads(ctx.command([*awscli, *args], timeout=50) or "{}")


def _tag(ctx: Context, *kinds: str) -> list[str]:
    return [
        json.dumps(dict(ResourceType=k, Tags=[dict(Key="RopluTrial", Value=ctx.name)]))
        for k in kinds
    ]


def aws_find(ctx: Context, kind: str) -> list[dict]:
    kind_arg, field = {
        "gateway": ("internet-gateways", "InternetGateways"),
        "vpc": ("vpcs", "Vpcs"),
        "subnet": ("subnets", "Subnets"),
        "instance": ("instances", "Reservations"),
        "volume": ("volumes", "Volumes"),
        "interface": ("network-interfaces", "NetworkInterfaces"),
    }[kind]
    rows = aws(
        ctx,
        "describe-" + kind_arg,
        "--filters",
        "Name=tag:RopluTrial,Values=" + ctx.name,
    )[field]
    if kind == "instance":
        rows = [i for r in rows for i in r["Instances"]]
    for row in rows:
        need(
            any(
                t["Key"] == "RopluTrial" and t["Value"] == ctx.name
                for t in row.get("Tags", row.get("TagSet", []))
            )
        )
    return rows


def _trial_group(ctx: Context, net: str) -> dict:
    (group,) = aws(
        ctx,
        "describe-security-groups",
        "--filters",
        "Name=vpc-id,Values=" + net,
        "Name=group-name,Values=default",
    )["SecurityGroups"]
    need(group["VpcId"] == net and group["GroupName"] == "default")
    return group


def _https(ctx: Context, net: str) -> str:
    # Only the new, disposable VPC's default group and main route are touched.
    need(ctx.state.get("creating") is True and ctx.state.get("network") == net)
    (vpc,) = aws_find(ctx, "vpc")
    need(vpc["VpcId"] == net)
    group = _trial_group(ctx, net)
    ident = group["GroupId"]
    for field, op in (("IpPermissions", "ingress"), ("IpPermissionsEgress", "egress")):
        if group[field]:
            aws(
                ctx,
                "revoke-security-group-" + op,
                "--group-id",
                ident,
                "--ip-permissions",
                json.dumps(group[field]),
            )
    aws(
        ctx,
        "authorize-security-group-egress",
        "--group-id",
        ident,
        "--ip-permissions",
        json.dumps(
            [
                dict(
                    IpProtocol="tcp",
                    FromPort=443,
                    ToPort=443,
                    IpRanges=[dict(CidrIp="0.0.0.0/0")],
                )
            ]
        ),
    )
    check = _trial_group(ctx, net)
    (rule,) = check["IpPermissionsEgress"]
    need(
        check["GroupId"] == ident
        and not check["IpPermissions"]
        and rule["IpProtocol"] == "tcp"
        and rule["FromPort"] == rule["ToPort"] == 443
        and rule["IpRanges"] == [dict(CidrIp="0.0.0.0/0")]
    )
    (table,) = aws(
        ctx,
        "describe-route-tables",
        "--filters",
        "Name=vpc-id,Values=" + net,
        "Name=association.main,Values=true",
    )["RouteTables"]
    need(table["VpcId"] == net)
    ctx.save(pending="gateway", table=table["RouteTableId"])
    gateway = aws(
        ctx,
        "create-internet-gateway",
        "--tag-specifications",
        *_tag(ctx, "internet-gateway"),
    )["InternetGateway"]["InternetGatewayId"]
    ctx.save(pending=None, gateway=gateway)
    aws(
        ctx,
        "attach-internet-gateway",
        "--internet-gateway-id",
        gateway,
        "--vpc-id",
        net,
    )
    made = aws(
        ctx,
        "create-route",
        "--route-table-id",
        table["RouteTableId"],
        "--destination-cidr-block",
        "0.0.0.0/0",
        "--gateway-id",
        gateway,
    )
    need(made.get("Return") is True)
    return ident


def _drop_gateway(ctx: Context) -> bool:
    gateways = aws_find(ctx, "gateway")
    need(len(gateways) <= 1)
    # An accepted create can be absent from a tag query until EC2 converges.
    # A lost delete reply is recoverable only for the recorded gateway.
    if not gateways:
        return ctx.state.get("pending") != "gateway" and ctx.state.get(
            "gateway"
        ) == ctx.state.get("gateway_delete_requested")
    for row in gateways:
        gid = row["InternetGatewayId"]
        need(gid == ctx.state.get("gateway"))
        for link in row["Attachments"]:
            net = ctx.state["network"]
            need(link["VpcId"] == net)
            table = ctx.state["table"]
            (route,) = aws(ctx, "describe-route-tables", "--route-table-ids", table)[
                "RouteTables"
            ]
            need(route["VpcId"] == net and route["RouteTableId"] == table)
            for dest in route["Routes"]:
                if dest.get("DestinationCidrBlock") == "0.0.0.0/0":
                    need(dest["GatewayId"] == gid)
                    aws(
                        ctx,
                        "delete-route",
                        "--route-table-id",
                        table,
                        "--destination-cidr-block",
                        "0.0.0.0/0",
                    )
            aws(
                ctx,
                "detach-internet-gateway",
                "--internet-gateway-id",
                gid,
                "--vpc-id",
                net,
            )
        ctx.save(gateway_delete_requested=gid)
        aws(ctx, "delete-internet-gateway", "--internet-gateway-id", gid)
    return not aws_find(ctx, "gateway")


def _aws_up(ctx: Context) -> None:
    vm = ctx.plan["vm"]
    cfg = ctx.config
    need(aws(ctx, "get-caller-identity")["Account"] == cfg["account"])
    (image,) = aws(ctx, "describe-images", "--image-ids", vm["image"])["Images"]
    need(
        image["OwnerId"] == vm["image_owner"]
        and image["Name"].startswith(vm["image_prefix"])
        and image["State"] == "available"
        and not image.get("ProductCodes")
    )
    need(
        not any(
            aws_find(ctx, k)
            for k in ("vpc", "subnet", "instance", "volume", "interface")
        )
    )
    guest = cfg.get("mode") == "guest-agent"
    if guest:
        need(not aws_find(ctx, "gateway"))
    ctx.save(creating=True, pending="vpc")
    net = aws(
        ctx,
        "create-vpc",
        "--cidr-block",
        vm["network_cidr"],
        "--tag-specifications",
        *_tag(ctx, "vpc"),
    )["Vpc"]["VpcId"]
    ctx.save(network=net, pending="subnet")
    sub = aws(
        ctx,
        "create-subnet",
        "--vpc-id",
        net,
        "--cidr-block",
        vm["subnet_cidr"],
        "--availability-zone",
        vm["availability_zone"],
        "--tag-specifications",
        *_tag(ctx, "subnet"),
    )["Subnet"]["SubnetId"]
    ctx.save(subnet=sub, pending=None)
    nics = [
        dict(
            DeviceIndex=0,
            SubnetId=sub,
            AssociatePublicIpAddress=guest,
            DeleteOnTermination=True,
        )
    ]
    if guest:
        nics[0]["Groups"] = [_https(ctx, net)]
    disk = [
        dict(
            DeviceName=image["RootDeviceName"],
            Ebs=dict(
                VolumeSize=vm["disk_gb"],
                VolumeType=vm["disk_type"],
                Encrypted=True,
                DeleteOnTermination=True,
            ),
        )
    ]
    ctx.save(launch=True, pending="instance")
    (vm,) = aws(
        ctx,
        "run-instances",
        "--client-token",
        ctx.name,
        "--count",
        "1",
        "--image-id",
        vm["image"],
        "--instance-type",
        vm["machine"],
        "--credit-specification",
        "CpuCredits=standard",
        "--network-interfaces",
        json.dumps(nics),
        "--block-device-mappings",
        json.dumps(disk),
        "--user-data",
        "file://" + str(ctx.directory / "init.sh"),
        "--instance-initiated-shutdown-behavior",
        "terminate",
        "--metadata-options",
        "HttpTokens=required,HttpPutResponseHopLimit=1",
        "--tag-specifications",
        *_tag(ctx, "instance", "volume", "network-interface"),
    )["Instances"]
    ctx.save(vm=vm["InstanceId"], pending=None)
    need(
        vm["SubnetId"] == sub
        and (guest or not vm.get("PublicIpAddress"))
        and not vm.get("IamInstanceProfile")
    )


def _aws_down(ctx: Context) -> None:
    need(aws(ctx, "get-caller-identity")["Account"] == ctx.config["account"])
    for tick in range(50):
        try:
            pending = ctx.state.get("pending")
            if pending:
                found = aws_find(ctx, pending)
                if not found and (tick < 6 or pending not in ("subnet", "instance")):
                    time.sleep(4)
                    continue
                # A refused create is never listed. EC2 keeps a VPC that holds a
                # subnet or an instance, so removing it proves that none was left.
                if found:
                    need(len(found) == 1)
                    pending_id = found[0][
                        "InternetGatewayId"
                        if pending == "gateway"
                        else pending.title() + "Id"
                    ]
                    key = {
                        "vpc": "network",
                        "subnet": "subnet",
                        "instance": "vm",
                        "gateway": "gateway",
                    }[pending]
                    ctx.save(pending=None, **{key: pending_id})
            rows = aws_find(ctx, "instance")
            need(len(rows) <= 1)
            for vm in rows:
                need(
                    vm["ClientToken"] == ctx.name
                    and (
                        vm["State"]["Name"] == "terminated"
                        or vm.get("VpcId") == ctx.state["network"]
                    )
                    and vm["InstanceId"] == ctx.state.get("vm", vm["InstanceId"])
                )
                if vm["State"]["Name"] in ("running", "pending", "stopped", "stopping"):
                    aws(ctx, "terminate-instances", "--instance-ids", vm["InstanceId"])
            if (not rows and ctx.state.get("launch") and tick < 6) or any(
                r["State"]["Name"] != "terminated" for r in rows
            ):
                time.sleep(4)
                continue
            if aws_find(ctx, "interface") or aws_find(ctx, "volume"):
                time.sleep(4)
                continue
            guest = ctx.config.get("mode") == "guest-agent"
            if guest and not _drop_gateway(ctx):
                time.sleep(4)
                continue
            for kind in ("subnet", "vpc"):
                for obj in aws_find(ctx, kind):
                    ident = obj[kind.title() + "Id"]
                    need(
                        ident
                        == ctx.state.get(
                            "network" if kind == "vpc" else "subnet", ident
                        )
                    )
                    aws(ctx, "delete-" + kind, "--" + kind + "-id", ident)
            counts = {
                k: len(aws_find(ctx, k))
                for k in ("vpc", "subnet", "volume", "interface")
            }
            if guest:
                counts["gateway"] = len(aws_find(ctx, "gateway"))
            counts["live"] = sum(
                r["State"]["Name"] != "terminated" for r in aws_find(ctx, "instance")
            )
            if not any(counts.values()):
                ctx.save(pending=None, remaining=counts)
                return
        except ValueError:
            pass
        time.sleep(4)
    raise ValueError("AWS cleanup pending")


def provision(ctx: Context) -> None:
    write(ctx.directory / "init.sh", script(ctx))
    if ctx.platform == "aws-ec2":
        _aws_up(ctx)
    elif ctx.platform == "gcp-compute":
        from roplu.provisioning.drivers import gce as provider_gce

        provider_gce.provision(ctx)
    else:
        from roplu.provisioning.drivers import oci as provider_oci

        provider_oci.provision(ctx)


def execute(ctx: Context) -> None:
    if ctx.platform == "oci":
        from roplu.provisioning.drivers import oci as provider_oci

        return provider_oci.execute(ctx)
    until = time.monotonic() + ctx.timeout
    while time.monotonic() < until:
        time.sleep(5)
        if ctx.platform == "aws-ec2":
            console = aws(
                ctx, "get-console-output", "--instance-id", ctx.state["vm"], "--latest"
            ).get("Output", "")
        else:
            from roplu.provisioning.drivers import gce as provider_gce

            console = provider_gce.console(ctx)
        if observe(ctx, console):
            return
    raise ValueError("no test marker")


def remove(ctx: Context) -> None:
    if not ctx.state.get("creating"):
        return
    if ctx.platform == "aws-ec2":
        _aws_down(ctx)
    elif ctx.platform == "gcp-compute":
        from roplu.provisioning.drivers import gce as provider_gce

        provider_gce.remove(ctx)
    else:
        from roplu.provisioning.drivers import oci as provider_oci

        provider_oci.remove(ctx)
