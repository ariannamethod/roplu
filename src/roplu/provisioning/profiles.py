"""Resolve the reviewed release defaults before hashing a provider plan."""

from importlib.resources import files
from ipaddress import IPv4Network
import re
import tomllib
from typing import Any

from roplu.evidence.records import canonical
from roplu.provisioning.core import digest

# Keep the format closed. A new key requires a driver and a review.
_COMMON = (
    "os architecture image_prefix python_machine guest_machine subnet_cidr disk_gb "
)
_VM = {
    "aws-ec2": _COMMON + "image_owner zone_suffix network_cidr disk_type",
    "gcp-compute": _COMMON
    + "image_project disk_type python_duration_s guest_duration_s",
    "oci": _COMMON + "network_cidr vpus_per_gb",
}
_SERVICES = {
    "aws-lambda": "runtime memory_mb",
    "azure-jobs": "cpu memory",
    "fly": "cpu_kind cpus memory_mb",
    "huggingface": "flavor",
    "defang": "cpus mem_limit pids_limit",
}
_PRIVATE = tuple(
    IPv4Network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def _check_field(key: str, value: Any) -> None:
    if key in {
        "disk_gb",
        "vpus_per_gb",
        "python_duration_s",
        "guest_duration_s",
        "memory_mb",
        "pids_limit",
    }:
        valid = type(value) is int and 0 < value <= 1024
    elif key in {"cpu", "cpus"}:
        valid = type(value) in (int, float) and 0 < value <= 1
    else:
        pattern = {
            "image_owner": r"[0-9]{12}",
            "zone_suffix": r"[a-z]",
            "os": r"[A-Za-z][A-Za-z0-9. -]{1,63}",
            "network_cidr": r"[0-9.]+/24",
            "subnet_cidr": r"[0-9.]+/28",
        }.get(key, r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
        valid = isinstance(value, str) and re.fullmatch(pattern, value) is not None
    if not valid:
        raise ValueError(f"invalid release profile field {key}")


def catalog() -> dict[str, Any]:
    """Read only the packaged resource, including when imported from a wheel."""
    with files(__package__).joinpath("profiles-v1.toml").open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("packaged execution profiles exceed 64 KiB")
    data = tomllib.loads(raw.decode("utf-8"))
    if (
        set(data) != {"version", "vm", "service"}
        or type(data["version"]) is not int
        or data["version"] != 1
    ):
        raise ValueError("unknown execution profile format")
    for group, schema in (("vm", _VM), ("service", _SERVICES)):
        rows = data[group]
        if not isinstance(rows, dict) or rows.keys() != schema.keys():
            raise ValueError("unexpected release profile list")
        for provider, row in rows.items():
            if not isinstance(row, dict) or set(row) != set(schema[provider].split()):
                raise ValueError(f"invalid release profile for {provider}")
            for key, value in row.items():
                _check_field(key, value)
    return data


def _private(value: str, prefix: int) -> IPv4Network:
    block = IPv4Network(value)
    if (
        block.prefixlen != prefix
        or str(block) != value
        or not any(block.subnet_of(net) for net in _PRIVATE)
    ):
        raise ValueError("expected a canonical private IPv4 range")
    return block


def _vm(platform: str, config: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    guest = config["mode"] == "guest-agent"
    options = config.get("vm", {})
    allowed = {"subnet_cidr"}
    if not guest:
        allowed.add("machine")
    if platform != "gcp-compute":
        allowed.add("network_cidr")
    if platform == "aws-ec2":
        allowed.add("availability_zone")
    if (
        not isinstance(options, dict)
        or not options.keys() <= allowed
        or not all(isinstance(v, str) for v in options.values())
    ):
        raise ValueError("unsupported VM option")

    python_machine = row.pop("python_machine")
    guest_machine = row.pop("guest_machine")
    machine = options.get("machine", guest_machine if guest else python_machine)
    if machine not in (python_machine, guest_machine):
        raise ValueError("unreviewed machine type")
    row.update(options)
    row["machine"] = machine
    subnet = _private(row["subnet_cidr"], 28)
    if "network_cidr" in row and not subnet.subnet_of(
        _private(row["network_cidr"], 24)
    ):
        raise ValueError("subnet must be inside the private VM network")

    image = config.get("image")
    if platform == "aws-ec2":
        pattern = r"ami-[0-9a-f]{17}"
        region = config.get("region")
        if not isinstance(region, str) or not re.fullmatch(
            "[a-z]{2}-[a-z]+-[1-9]", region
        ):
            raise ValueError("invalid AWS region")
        zone = row.setdefault("availability_zone", region + row.pop("zone_suffix"))
        if not re.fullmatch(re.escape(region) + "[a-z]", zone):
            raise ValueError("availability zone outside approved region")
    elif platform == "gcp-compute":
        pattern = re.escape(row["image_prefix"]) + r"[0-9]{8}"
        python_seconds = row.pop("python_duration_s")
        guest_seconds = row.pop("guest_duration_s")
        row["duration_s"] = guest_seconds if guest else python_seconds
        row["availability_zone"] = config.get("zone")
    else:
        pattern = re.escape(row["image_prefix"]) + r"[0-9][0-9.-]{0,63}"
    if not isinstance(image, str) or not re.fullmatch(pattern, image):
        raise ValueError("image does not match the reviewed VM profile")
    row["image"] = image
    if "region" in config:
        row["region"] = config["region"]
    return row


def resolve(platform: str, config: dict[str, Any]) -> dict[str, Any]:
    """Return a fresh snapshot. No provider or credential access."""
    if config.get("mode") in ("isolated-python", "guest-agent"):
        if platform not in _VM:
            raise ValueError("no isolated profile for this platform")
        group = "vm"
    elif platform in _SERVICES:
        group = "service"
    else:
        return {}
    data = catalog()
    row = data[group][platform]
    identity = dict(version=data["version"], profile_sha256=digest(canonical(row)))
    if group == "vm":
        row = _vm(platform, config, row)
    return {group: {**identity, **row}}


def matches(plan: dict[str, Any], config: dict[str, Any]) -> bool:
    """Reject even numerically equal values with a different JSON type."""
    supplied = {k: plan[k] for k in ("vm", "service") if k in plan}
    return canonical(supplied) == canonical(resolve(plan["platform"], config))
