"""Plan and check the dedicated, opt-in VM agent profile."""

import base64
import json
from importlib.resources import files
import re
import zlib

from roplu.provisioning import guest_agent as guest, output as provider_output, profiles
from roplu.provisioning.core import Context, digest
from roplu.evidence.records import canonical

MODE = "guest-agent"


def source() -> bytes:
    return files(guest.__package__).joinpath("guest_agent.py").read_bytes()


def oci_fetch_source() -> bytes:
    return files(guest.__package__).joinpath("oci_fetch.py").read_bytes()


def profile(platform: str, address: str | None = None) -> dict:
    if address is not None and (platform != "oci" or address != "ephemeral-ipv4"):
        raise ValueError("unsupported guest network selection")
    return dict(
        model=guest.MODEL,
        engine=guest.ENGINE,
        assets={k: v[1] for k, v in guest.ASSETS.items()},
        agent_sha256=digest(source()),
        machine=profiles.catalog()["vm"][platform]["guest_machine"],
        bootstrap="outbound-https",
        inbound="deny",
        address="private-nat"
        if platform == "oci" and address is None
        else "ephemeral-ipv4",
        inference="offline-cpu",
        dataset="synthetic-drill-v1",
        **({"fetch_sha256": digest(oci_fetch_source())} if address else {}),
    )


def _hex(value: object, width: int) -> bool:
    return (
        isinstance(value, str)
        and len(value) == width
        and re.fullmatch("[a-f0-9]+", value) is not None
    )


def check_output(value: dict, stage: str) -> None:
    if not isinstance(value, dict) or stage not in guest.STAGES:
        raise ValueError("unknown agent result")
    common = {
        "stage",
        "trace",
        "model",
        "engine",
        "model_sha256",
        "boot",
        "arch",
        "inference",
        "challenge",
        "count",
        "digest",
    }
    extras = (
        {"snapshot", "image_sha256"},
        {"rows", "candidates", "input_sha256"},
        {"unknown", "audited", "parity", "input_sha256"},
    )
    idx = guest.STAGES.index(stage)
    if (
        set(value) != common | extras[idx]
        or value["stage"] != stage
        or value["model"] != guest.MODEL
        or value["engine"] != guest.ENGINE
        or value["model_sha256"] != guest.ASSETS["model.gguf"][1]
        or value["arch"] != "x86_64"
        or value["inference"] != "guest-cpu"
        or not _hex(value["boot"], 24)
        or not _hex(value["challenge"], 16)
        or type(value["count"]) is not int
        or value["count"] != 22
        or value["digest"] != digest(guest.pack(guest.inventory()))
        or len(canonical(value)) > 2048
    ):
        raise ValueError("unexpected guest model, inventory or scope")
    trace = value["trace"]
    if not isinstance(trace, list) or len(trace) not in ((2, 3) if idx == 1 else (2,)):
        raise ValueError("incomplete guest trace")
    tools: tuple[tuple[str, str], ...] = (
        (("online_backup", "export_rows"), ("quick_check", "integrity_check")),
        (("restore_A", "restore_B"), ("integrity_check", "quick_check")),
        (("compare_sql", "compare_rows"), ("audit_all", "audit_unknown")),
    )[idx]
    if len(trace) == 3:
        tools = (tools[0], ("recover_backup", "recover_copy"), tools[1])
    for i, t in enumerate(trace):
        if (
            not isinstance(t, dict)
            or set(t) != {"token", "tool", "ms", "prompt"}
            or t["token"] not in ("A", "B")
            or t["tool"] != tools[i][int(t["token"] == "B")]
            or type(t["ms"]) is not int
            or not 1 <= t["ms"] <= 150000
            or not _hex(t["prompt"], 64)
        ):
            raise ValueError("invalid guest model decision")
    if idx and not _hex(value["input_sha256"], 64):
        raise ValueError("missing input digest")
    if idx == 0:
        inflater = zlib.decompressobj()
        if not isinstance(value["snapshot"], str):
            raise ValueError("invalid snapshot encoding")
        try:
            raw = inflater.decompress(
                base64.b64decode(value["snapshot"], validate=True), 8193
            )
        except zlib.error as exc:
            raise ValueError("invalid snapshot compression") from exc
        if (
            not inflater.eof
            or inflater.unused_data
            or not raw.startswith(b"SQLite format 3\0")
            or len(raw) != 8192
            or digest(raw) != value["image_sha256"]
        ):
            raise ValueError("invalid snapshot")
    if idx == 1:
        good = int(int(value["challenge"][0], 16) % 2 == 0)
        states = ["CORRUPT", "CORRUPT"]
        states[good] = "VALID"
        if (
            value["candidates"] != states
            or guest.pack(value["rows"]) != guest.pack(guest.inventory())
            or (trace[0]["token"] == "AB"[good]) != (len(trace) == 2)
        ):
            raise ValueError("invalid restored rows or candidate")
    if idx == 2 and (
        type(value["unknown"]) is not int
        or type(value["audited"]) is not int
        or value["unknown"] != 2
        or value["parity"] is not True
        or value["audited"] != (22 if trace[-1]["token"] == "A" else 2)
    ):
        raise ValueError("unconfirmed parity")


def mission(data: bytes) -> dict:
    value = json.loads(data)
    if (
        not isinstance(value, dict)
        or canonical(value) != data
        or value.get("stage") not in guest.STAGES
        or not isinstance(value.get("challenge"), str)
        or not re.fullmatch("[a-f0-9]{16}", value["challenge"])
    ):
        raise ValueError("expected a canonical synthetic recovery task")
    idx = guest.STAGES.index(value["stage"])
    if set(value) != (
        {"stage", "challenge", "prior"} if idx else {"stage", "challenge"}
    ):
        raise ValueError("invalid agent inputs")
    if idx:
        check_output(value["prior"], guest.STAGES[idx - 1])
    return value


def verify(ctx: Context, value: dict) -> None:
    data = ctx.test.read_bytes()
    if digest(data) != ctx.plan.get("test_sha256"):
        raise ValueError("agent input changed")
    task = mission(data)
    check_output(value, task["stage"])
    if (
        ctx.plan["agent"] != profile(ctx.platform, ctx.config.get("address"))
        or task["challenge"] != value["challenge"]
        or "prior" in task
        and value["input_sha256"] != digest(canonical(task["prior"]))
    ):
        raise ValueError("guest result differs from the reviewed task")


def script(ctx: Context, marker: str) -> bytes:
    body = source()
    if ctx.plan["agent"]["agent_sha256"] != digest(body):
        raise ValueError("guest program changed")
    program = base64.b64encode(zlib.compress(body, 9)).decode()
    task = base64.b64encode(ctx.test.read_bytes()).decode()
    header = "#cloud-boothook\n" if ctx.platform == "oci" else ""
    fetch_setup = ""
    fetch = '"$worker" fetch'
    extra_codes = ""
    if ctx.platform == "oci" and ctx.config.get("address") == "ephemeral-ipv4":
        # Ubuntu cloud-final runs after network configuration and root expansion.
        header = ""
        script_body = oci_fetch_source()
        if ctx.plan["agent"].get("fetch_sha256") != digest(script_body):
            raise ValueError("OCI bootstrap changed")
        encoded = base64.b64encode(script_body).decode("ascii")
        fetch_setup = (
            f"printf '%s' '{encoded}' | base64 -d >fetch.py\n"
            f'test "$(sha256sum fetch.py | cut -c1-64)" = "{digest(script_body)}"\n'
            "chmod 444 fetch.py\nhelper=$PWD/fetch.py\n"
        )
        fetch = '"$helper" "$worker"'
        extra_codes = "|5[1-9]"
    shutdown = "sleep 150; systemctl poweroff" if ctx.platform == "aws-ec2" else ":"
    # The bootstrap obtains fixed public files as nobody. The unprivileged
    # inference process gets a fresh network namespace without any interfaces.
    boot = (
        header
        + f"""#!/bin/sh
set -eu
umask 077
mkdir /run/{ctx.name} || exit 0
cd /run/{ctx.name}
job=$(mktemp -d /var/tmp/roplu.XXXXXXXX)
trap 'rm -rf -- "$job"; sync; {shutdown}' EXIT
chown nobody "$job"
printf '%s' '{program}' | /usr/bin/python3 -I -B -c 'import sys,base64,zlib;sys.stdout.buffer.write(zlib.decompress(base64.b64decode(sys.stdin.buffer.read())))' >agent.py
printf '%s' '{task}' | base64 -d >task
test "$(sha256sum agent.py | cut -d' ' -f1)" = "{digest(body)}"
test "$(sha256sum task | cut -d' ' -f1)" = "{ctx.plan["test_sha256"]}"
chmod 711 .
chmod 444 agent.py
ulimit -c 0
worker=$PWD/agent.py
{fetch_setup}status=FAIL
step=download
code=48
if (cd "$job" && timeout -k 4 180 runuser -u nobody -- env -i PATH=/usr/bin:/bin /usr/bin/python3 -I -B {fetch}) </dev/null >/dev/null 2>&1; then
  step=inference
  if (cd "$job" && ulimit -f 128 && ulimit -t 280 && timeout -k 4 310 unshare --net -- runuser -u nobody -- env -i PATH=/usr/bin:/bin /usr/bin/python3 -I -B "$worker" run) <task >output 2>/dev/null; then
    status=PASS
  else
    code=$?
  fi
else
  code=$?
fi
if ! rm -rf -- "$job"; then status=FAIL; code=47; fi
{provider_output.emit(marker)}if [ "$status" = FAIL ]; then
  case "$code" in
    4[1-8]{extra_codes}) ;;
    124) code=44 ;;
    132) code=41 ;;
    137) code=42 ;;
    *) code=48 ;;
  esac
  step="$step $code"
fi
printf '%s %s\\n' '{marker} STEP' "$step" >/dev/ttyS0
printf '%s %s\\n' '{marker}' "$status" >/dev/ttyS0
"""
    )
    data = boot.encode()
    if len(data) > 16384:
        raise ValueError("agent startup payload too large")
    return data
