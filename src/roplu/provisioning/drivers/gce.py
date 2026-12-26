"""Compute Engine one-shot VM. Requires a dedicated project with no startup metadata."""

import ipaddress
import json
import time
from typing import Any
from roplu.provisioning.core import Context
from roplu.provisioning.drivers.island import need


def _call(ctx: Context, *args: str) -> Any:
    return json.loads(
        ctx.command(
            [
                "gcloud",
                "compute",
                *args,
                "--project=" + ctx.config["project"],
                "--quiet",
                "--format=json",
            ],
            timeout=150,
        )
        or "null"
    )


def _objects(ctx: Context) -> dict[str, tuple[str, str, list[str]]]:
    name = ctx.name
    zone = ctx.config["zone"]
    # Removal order. The subnet goes before the rules, so a VM that is listed late
    # still has them.
    return {
        "vm": ("instances", name, ["--zone=" + zone]),
        "disk": ("disks", name, ["--zone=" + zone]),
        "sub": ("networks subnets", name, ["--region=" + zone[:-2]]),
        **({"https": ("firewall-rules", name + "-https", [])} if _guest(ctx) else {}),
        "out": ("firewall-rules", name + "-out", []),
        "in": ("firewall-rules", name + "-in", []),
        "net": ("networks", name, []),
    }


def _find(ctx: Context, key: str) -> dict:
    kind, name, _ = _objects(ctx)[key]
    rows = _call(ctx, *kind.split(), "list", "--filter=name=" + name)
    need(isinstance(rows, list) and len(rows) <= 1)
    if not rows:
        return {}
    need(rows[0]["name"] == name)
    return rows[0]


def _guest(ctx: Context) -> bool:
    return ctx.config.get("mode") == "guest-agent"


def _verify_rule(ctx: Context, key: str, item: dict) -> None:
    inbound = key == "in"
    allow = key == "https"
    ranges = "sourceRanges" if inbound else "destinationRanges"
    need(
        item.get("network", "").endswith("/networks/" + ctx.name)
        and not item.get("disabled")
        and item.get("direction") == ("INGRESS" if inbound else "EGRESS")
        and item.get(ranges) == ["0.0.0.0/0"]
        and str(item.get("priority")) == ("1" if key == "out" else "0")
        and not any(item.get(k) for k in ("targetTags", "targetServiceAccounts"))
        and not item.get("denied" if allow else "allowed")
        and item.get("allowed" if allow else "denied")
        == (
            [{"IPProtocol": "tcp", "ports": ["443"]}]
            if allow
            else [{"IPProtocol": "all"}]
        )
    )


def _read_address(ctx: Context, item: dict) -> str:
    interfaces = item.get("networkInterfaces", [])
    need(len(interfaces) == 1)
    nic = interfaces[0]
    configs = nic.get("accessConfigs", [])
    need(
        nic.get("network", "").endswith("/networks/" + ctx.name)
        and nic.get("subnetwork", "").endswith("/subnetworks/" + ctx.name)
        and not nic.get("ipv6AccessConfigs")
        and len(configs) == 1
        and configs[0].get("type") == "ONE_TO_ONE_NAT"
    )
    raw = configs[0].get("natIP")
    need(isinstance(raw, str))
    return str(ipaddress.IPv4Address(raw))


def _reserved(ctx: Context) -> int:
    # Ephemeral IPv4 belongs to the VM's access config. A promoted static
    # address would outlive the VM. Verify its absence, never delete it.
    ip = str(ipaddress.IPv4Address(ctx.state["ephemeral_ipv4"]))
    rows = _call(ctx, "addresses", "list", "--filter=address=" + ip)
    need(isinstance(rows, list))
    return len(rows)


def provision(ctx: Context) -> None:
    vm = ctx.plan["vm"]
    name = ctx.name
    info = _call(ctx, "project-info", "describe")
    need(
        info["name"] == ctx.config["project"]
        and not info.get("commonInstanceMetadata", {}).get("items")
    )
    need(not any(_find(ctx, k) for k in _objects(ctx)))
    ctx.save(creating=True)
    objects = _objects(ctx)
    guest = _guest(ctx)
    resources = [
        ("net", ["--subnet-mode=custom"]),
        ("sub", ["--network=" + name, "--range=" + vm["subnet_cidr"]]),
        (
            "in",
            [
                "--network=" + name,
                "--direction=INGRESS",
                "--source-ranges=0.0.0.0/0",
                "--action=DENY",
                "--rules=all",
                "--priority=0",
            ],
        ),
        (
            "out",
            [
                "--network=" + name,
                "--direction=EGRESS",
                "--destination-ranges=0.0.0.0/0",
                "--action=DENY",
                "--rules=all",
                "--priority=1" if guest else "--priority=0",
            ],
        ),
    ]
    if guest:
        # Lower numbers take precedence. Install the deny rule first.
        resources.append(
            (
                "https",
                [
                    "--network=" + name,
                    "--direction=EGRESS",
                    "--destination-ranges=0.0.0.0/0",
                    "--action=ALLOW",
                    "--rules=tcp:443",
                    "--priority=0",
                ],
            )
        )
    resources.append(
        (
            "vm",
            [
                "--machine-type=" + vm["machine"],
                # Omit both address flags for an ephemeral external IPv4.
                *([] if guest else ["--no-address"]),
                "--no-service-account",
                "--no-scopes",
                "--subnet=" + name,
                "--image-project=" + vm["image_project"],
                "--image=" + vm["image"],
                "--boot-disk-type=" + vm["disk_type"],
                f"--boot-disk-size={vm['disk_gb']}GB",
                "--boot-disk-auto-delete",
                "--no-restart-on-failure",
                f"--max-run-duration={vm['duration_s']}s",
                "--instance-termination-action=DELETE",
                "--metadata=block-project-ssh-keys=TRUE",
                "--metadata-from-file=startup-script=" + str(ctx.directory / "init.sh"),
                "--labels=roplu=" + name,
            ],
        )
    )
    for key, params in resources:
        kind, target, zone = objects[key]
        ctx.save(requested=key)
        _call(
            ctx,
            *kind.split(),
            "create",
            target,
            *zone,
            *params,
            "--description=" + name,
        )
        item = _find(ctx, key)
        need(item.get("description") == name)
        ctx.save(**{key: str(item["id"])})
        if guest and key in ("in", "out", "https"):
            _verify_rule(ctx, key, item)
        if key == "vm":
            need(item.get("machineType", "").endswith("/machineTypes/" + vm["machine"]))
            if guest:
                ctx.save(ephemeral_ipv4=_read_address(ctx, item))
                duration = item.get("scheduling", {}).get("maxRunDuration", {})
                need(
                    str(duration.get("seconds")) == str(vm["duration_s"])
                    and not duration.get("nanos")
                    and _reserved(ctx) == 0
                )
            else:
                need(not item["networkInterfaces"][0].get("accessConfigs"))
            need(not item.get("serviceAccounts"))
            need(
                len(item["disks"]) == 1
                and item["disks"][0]["autoDelete"]
                and item["disks"][0]["source"].endswith("/" + name)
            )
            need(item["scheduling"]["instanceTerminationAction"] == "DELETE")
            disk = _find(ctx, "disk")
            need(disk.get("users") == [item["selfLink"]])
            ctx.save(disk=str(disk["id"]))


def console(ctx: Context) -> str:
    return ctx.command(
        [
            "gcloud",
            "compute",
            "instances",
            "get-serial-port-output",
            ctx.name,
            "--zone=" + ctx.config["zone"],
            "--project=" + ctx.config["project"],
            "--port=1",
            "--start=0",
            "--quiet",
        ],
        timeout=35,
    )


def remove(ctx: Context) -> None:
    for key, (kind, target, zone) in _objects(ctx).items():
        for _ in range(6):
            item = _find(ctx, key)
            if not item:
                if key == ctx.state.get("requested") and key not in ctx.state:
                    time.sleep(4)
                    continue
                break
            if key == "disk":
                # The boot disk is bound to the VM and auto-deleted. Never delete an unbound namesake.
                time.sleep(4)
                continue
            need(
                item.get("description") == ctx.name
                and (key not in ctx.state or str(item["id"]) == ctx.state[key])
            )
            if key not in ctx.state:
                ctx.save(**{key: str(item["id"])})
            if key == "vm":
                need(item["labels"]["roplu"] == ctx.name)
                if _guest(ctx):
                    # Recover a lost create reply. Missing or changed address
                    # evidence holds the receipt, never the owned machine.
                    try:
                        address = _read_address(ctx, item)
                    except (AttributeError, TypeError, ValueError):
                        ctx.save(address_unconfirmed=True)
                    else:
                        if address != ctx.state.get("ephemeral_ipv4", address):
                            ctx.save(address_unconfirmed=True)
                        elif "ephemeral_ipv4" not in ctx.state:
                            ctx.save(ephemeral_ipv4=address)
            try:
                _call(ctx, *kind.split(), "delete", target, *zone)
            except ValueError:
                time.sleep(4)
        else:
            # A refused create is never listed. Compute Engine keeps a subnet that
            # holds a VM and a network that holds a subnet or a rule, so removing
            # both proves that nothing was left behind.
            if item or key == "net":
                raise ValueError("resource retirement incomplete")
    remaining = {k: int(bool(_find(ctx, k))) for k in _objects(ctx)}
    if _guest(ctx):
        # A missing VM proves its access config is gone. Independently check
        # that no reservation for that exact IPv4 remains in this project.
        remaining["ephemeral_ipv4"] = (
            _reserved(ctx) if "ephemeral_ipv4" in ctx.state else 0
        )
        need(not ctx.state.get("address_unconfirmed"))
        need("vm" not in ctx.state or "ephemeral_ipv4" in ctx.state)
    need(not any(remaining.values()))
    ctx.save(remaining=remaining)
