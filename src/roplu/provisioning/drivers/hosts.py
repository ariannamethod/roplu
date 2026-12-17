"""Disposable, private Docker VMs and pre-enrolled SSH peers.

No capacity comes from inventory. Each job goes through the same verified
peer protocol. A Terraform workspace belongs to exactly one private run.
"""

from __future__ import annotations

import hashlib
import io
import tarfile
import secrets
import ipaddress
import json
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from roplu.workers import peers, registry
from roplu.evidence import records
from roplu.execution import workload
from roplu.provisioning.core import source_root, write
from roplu.provisioning.worker_bundle import add_worker_files
from roplu.state.db import Database
from roplu.state.documents import _object

if TYPE_CHECKING:
    from roplu.provisioning.core import Context

_PAIRED = ("nas", "debian")
_DO = "digitalocean"
_TF = {
    "aws-ec2": (
        "aws",
        "aws_instance",
        "account_id region ami_id instance_type subnet_id security_group_id",
    ),
    "gcp-compute": (
        "gcp",
        "google_compute_instance",
        "project_id zone machine_type subnetwork_name image",
    ),
    "azure-vm": (
        "azure",
        "azurerm_linux_virtual_machine",
        "tenant_id subscription_id resource_group_name location size source_image_id subnet_id network_security_group_id admin_public_key",
    ),
    "oci": (
        "oci",
        "oci_core_instance",
        "region compartment_id availability_domain image_id subnet_id nsg_id",
    ),
}
SUPPORTED = (*_PAIRED, *_TF, _DO)
_SOURCE = Path(__file__).resolve().parents[4] / "deployment"
_FLEET = Path("terraform/modules/fleet/main.tf")
_NIC = "azurerm_network_interface"
_ASSOC = _NIC + "_security_group_association"


def _need(ok: Any, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _revision(ctx: Context) -> str:
    raw = ctx.test.read_bytes()
    if ctx.config.get("builtin") is True:
        sample = workload.demo()
        _need(
            raw == next(iter(json.loads(sample).values())).encode(),
            "Builtin source differs",
        )
        return workload.revision(sample)
    return workload.revision(workload.encode({"job.test.cjs": raw.decode("utf-8")}))


def _controller(ctx: Context) -> tuple[Database, str]:
    if ctx.platform not in _PAIRED or _disposable(ctx):
        return Database(ctx.directory / "controller"), ctx.name
    name = ctx.config["peer"]
    db = Database(Path(ctx.config["controller"]), initialize=False)
    with db.read() as conn:
        peer = peers._get(conn, "peer:" + name)
        _need(
            peer["platform"] == ctx.platform and peer["id"] == name,
            "Peer belongs to another platform",
        )
    return db, name


def _exact(obj: Any, words: str) -> None:
    _need(
        isinstance(obj, dict) and set(obj) == set(words.split()),
        "Unexpected host settings",
    )
    _need(
        all(
            isinstance(v, str) and 0 < len(v) < 1024 and v.isprintable()
            for v in obj.values()
        ),
        "Invalid host settings",
    )


def validate(ctx: Context) -> None:
    source_root()
    cfg = dict(ctx.config)
    _need(type(cfg.pop("builtin", False)) is bool, "Expected boolean builtin")
    _need(ctx.platform in SUPPORTED, "Unsupported VM platform")
    _revision(ctx)
    if ctx.platform in _PAIRED:
        if _disposable(ctx):
            _exact(
                cfg,
                "mode ssh runtime_archive runtime_sha256"
                if "runtime_archive" in cfg
                else "mode ssh",
            )
            peers._ssh_target(cfg["ssh"])
            _runtime(ctx)
            return
        _exact(cfg, "controller peer")
        registry._validate_id(cfg["peer"])
        _need(
            Path(cfg["controller"]).is_absolute(),
            "Expected an absolute controller path",
        )
        try:
            _controller(ctx)
        except (OSError, KeyError, sqlite3.Error):
            raise ValueError("Existing controller or pairing unavailable") from None
        return
    target = cfg.pop("target", None)
    _exact(cfg, "user")
    _need(
        re.fullmatch("[a-z_][a-z0-9_-]{0,30}", cfg["user"]) and cfg["user"] != "root",
        "Use a non-root operator",
    )
    if ctx.platform == _DO:
        _exact(target, "vpc_uuid image region size ssh_key_id")
        _need(
            re.fullmatch(
                "[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", target["vpc_uuid"]
            ),
            "Invalid VPC",
        )
        for field in ("image", "ssh_key_id"):
            _need(
                re.fullmatch("[1-9][0-9]{0,17}", target[field]),
                "Use a pinned numeric ID",
            )
        for field in ("size", "region"):
            _need(
                re.fullmatch("[a-z0-9][a-z0-9-]{1,62}", target[field]),
                "Invalid Droplet setting",
            )
    else:
        _exact(target, _TF[ctx.platform][2])
        _need(
            (
                _SOURCE / "cloud/session" / (_TF[ctx.platform][0] + "_override.tf")
            ).is_file(),
            "Run Terraform mode from a complete source checkout",
        )
        if ctx.platform == "azure-vm":
            _need(cfg["user"] == "ropluadmin", "Azure image uses ropluadmin")


def _private(text: str) -> str:
    ip = ipaddress.IPv4Address(text)
    _need(
        any(
            ip in ipaddress.IPv4Network(n)
            for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ),
        "Expected a private IPv4 address",
    )
    return str(ip)


def _db_result(ctx: Context, db: Database, name: str) -> dict:
    # The peer transaction commits identity before its first transport call.
    # Discover the original dispatch even if this process died between writes.
    with db.read() as conn:
        rows = conn.execute(
            "SELECT value FROM settings WHERE key GLOB 'dispatch:*' AND json_extract(value,'$.task')=?",
            (ctx.name,),
        ).fetchall()
        _need(len(rows) == 1, "Could not bind exactly one original peer dispatch")
        job = peers.checked_receipt(conn, json.loads(rows[0][0])["id"])
    _need(
        job["peer"] == name and job["revision"] == ctx.state["source_revision"],
        "Peer receipt mismatch",
    )
    if job["phase"] not in ("NOT_STARTED", "RELEASED"):
        job = _exchange(ctx, db, name, "recover", operation=job["id"])
    _need(
        job["phase"] in ("NOT_STARTED", "RELEASED"),
        "Original peer job still requires recovery",
    )
    ctx.save(peer_attempt=job["id"], peer_terminal=job["phase"])
    if job["phase"] == "RELEASED":
        write(ctx.directory / "execution.json", records.canonical(job["record"]))
        ctx.save(
            record_digest=job["record"]["record_digest"],
            result_sha256=job["record"]["artifact"]["digest"][7:],
            peer_record_sha256=hashlib.sha256(
                records.canonical(job["record"])
            ).hexdigest(),
        )
    return job


def execute(ctx: Context) -> None:
    try:
        db, name = _controller(ctx)
        revision = _revision(ctx)
        ctx.save(source_revision=revision)
        try:
            _exchange(ctx, db, name, "run", task=ctx.name, revision=revision)
        except peers.PeerError:
            # Reconcile this attempt only. Never submit it again.
            pass
        job = _db_result(ctx, db, name)
        if job["outcome"] == "FAILED":
            ctx.result = "failed"
        _need(
            job["outcome"] == "SUCCEEDED", "The peer did not confirm a successful test"
        )
    except (KeyError, OSError, sqlite3.Error):
        raise ValueError("Cannot verify original peer dispatch") from None


def _root(ctx: Context) -> Path:
    return (
        ctx.directory
        / "terraform-session"
        / "cloud"
        / (_TF[ctx.platform][0] + "-private-host")
    )


def _prepare(ctx: Context) -> None:
    session = ctx.directory / "terraform-session"
    session.mkdir(mode=0o700)
    root = _root(ctx)
    root.mkdir(parents=True)
    (session / _FLEET).parent.mkdir(parents=True)
    for filename in ("main.tf", ".terraform.lock.hcl"):
        shutil.copyfile(_SOURCE / "cloud" / root.name / filename, root / filename)
    shutil.copyfile(_SOURCE / _FLEET, session / _FLEET)
    shutil.copyfile(
        _SOURCE / "cloud/session" / (_TF[ctx.platform][0] + "_override.tf"),
        root / "session_override.tf",
    )
    (root / "session.auto.tfvars.json").write_bytes(
        records.canonical(
            {
                "create_host": True,
                "target": {**ctx.config["target"], "node_id": ctx.name},
            }
        )
    )
    (root / "cli.tfrc").write_text("disable_checkpoint = true\n")
    ctx.save(tf_inputs=_inputs(ctx))


def _inputs(ctx: Context) -> str:
    root = _root(ctx)
    files = [
        f
        for f in root.iterdir()
        if f.name.endswith((".tf", ".tf.json", ".tfvars", ".tfvars.json"))
    ]
    files.extend(
        (root / "cli.tfrc", root / ".terraform.lock.hcl", root.parents[1] / _FLEET)
    )
    _need(
        not root.is_symlink() and all(not f.is_symlink() for f in files),
        "Unexpected Terraform links",
    )
    return hashlib.sha256(
        records.canonical(
            {
                str(f.relative_to(ctx.directory)): hashlib.sha256(
                    f.read_bytes()
                ).hexdigest()
                for f in files
            }
        )
    ).hexdigest()


def _tf(ctx: Context, *args: str) -> str:
    root = _root(ctx)
    _need(_inputs(ctx) == ctx.state["tf_inputs"], "Session configuration changed")
    # No inherited TF_WORKSPACE, TF_DATA_DIR, extra flags, or default CLI overrides.
    clean = ["env"]
    for key in sorted(os.environ):
        if key.startswith("TF_"):
            clean.extend(["-u", key])
    return ctx.command(
        [
            *clean,
            "TF_IN_AUTOMATION=1",
            f"TF_CLI_CONFIG_FILE={root / 'cli.tfrc'}",
            "terraform",
            *args,
        ],
        cwd=root,
        timeout=ctx.timeout,
    )


def _addresses(ctx: Context) -> set[str]:
    types = [_TF[ctx.platform][1]]
    if ctx.platform == "azure-vm":
        types.extend((_NIC, _ASSOC))
    return {t + ".host[0]" for t in types}


def _check_identity(ctx: Context, address: str, values: dict) -> None:
    if ctx.platform == "aws-ec2":
        owner = values["tags"]["Name"]
    elif ctx.platform == "oci":
        owner = values["display_name"]
    elif address.startswith(_ASSOC + "."):
        _need(
            values["network_interface_id"].endswith("/" + ctx.name + "-nic")
            and values["network_security_group_id"]
            == ctx.config["target"]["network_security_group_id"],
            "Unexpected NSG association",
        )
        return
    else:
        owner = values["name"]
    expected = ctx.name + ("-nic" if address.startswith(_NIC + ".") else "")
    _need(owner == expected, "Unexpected VM owner")


def _plan(ctx: Context, *, destroy: bool) -> dict:
    dest = "retire.tfplan" if destroy else "create.tfplan"
    _tf(
        ctx,
        "plan",
        "-input=false",
        "-no-color",
        "-out=" + dest,
        *(["-destroy"] if destroy else []),
    )
    plan = json.loads(_tf(ctx, "show", "-json", dest), object_pairs_hook=_object)
    _need(
        not plan.get("errored")
        and not plan.get("deferred_changes")
        and not plan.get("resource_drift"),
        "Unexpected Terraform plan drift",
    )
    known = ctx.state.get("vm_ids", {})
    seen: dict[str, str] = {}
    for item in plan.get("resource_changes", []):
        address = item["address"]
        change = item["change"]
        _need(
            address in _addresses(ctx)
            and address not in seen
            and change["actions"] == (["delete"] if destroy else ["create"]),
            "Unexpected Terraform plan operation",
        )
        if destroy:
            data = change["before"]
            _check_identity(ctx, address, data)
            _need(
                data["id"] and (not known or known.get(address) == data["id"]),
                "Terraform target changed",
            )
            seen[address] = data["id"]
        else:
            _need(
                change["before"] is None and not change.get("importing"),
                "Existing instance in create plan",
            )
            seen[address] = ""
    if not destroy:
        _need(set(seen) == _addresses(ctx), "Incomplete VM plan")
    return seen


def _terraform_create(ctx: Context) -> str:
    _prepare(ctx)
    _tf(ctx, "init", "-input=false", "-lockfile=readonly", "-no-color")
    _plan(ctx, destroy=False)
    ctx.save(vm_requested=True)
    _tf(ctx, "apply", "-input=false", "-no-color", "create.tfplan")
    resources = json.loads(_tf(ctx, "show", "-json"), object_pairs_hook=_object)[
        "values"
    ]["root_module"]["resources"]
    ids = {}
    values = {}
    for resource in resources:
        key = resource["address"]
        _need(key in _addresses(ctx) and key not in ids, "Unexpected Terraform state")
        entry = resource["values"]
        _check_identity(ctx, key, entry)
        _need(entry["id"], "Missing VM resource ID")
        ids[key] = entry["id"]
        values[key] = entry
    _need(set(ids) == _addresses(ctx), "Missing Terraform VM resources")
    ctx.save(vm_ids=ids)
    vm = values[_TF[ctx.platform][1] + ".host[0]"]
    if ctx.platform == "azure-vm":
        return values[_NIC + ".host[0]"]["private_ip_address"]
    if ctx.platform == "gcp-compute":
        return vm["network_interface"][0]["network_ip"]
    return vm["private_ip"]


def _terraform_remove(ctx: Context) -> None:
    if not ctx.state.get("vm_requested"):
        return
    state = _root(ctx) / "terraform.tfstate"
    previous = _root(ctx) / "before-retirement.tfstate"
    _need(
        state.is_file() and not state.is_symlink(),
        "VM create unconfirmed. Check the cloud account by run name.",
    )
    ids = _plan(ctx, destroy=True)
    if ids:
        if "retire_ids" not in ctx.state:
            snapshot = state.read_bytes()
            write(previous, snapshot)
            ctx.save(
                retire_ids=ids, retire_state_sha256=hashlib.sha256(snapshot).hexdigest()
            )
        else:
            _need(
                all(ctx.state["retire_ids"].get(k) == v for k, v in ids.items()),
                "Deletion target changed",
            )
        _tf(ctx, "apply", "-input=false", "-no-color", "retire.tfplan")
    # A zero exit status from apply alone is insufficient. Confirm that the
    # run's workspace is empty. A lost create reply with no IDs stays unknown.
    _need(not _tf(ctx, "state", "list").strip(), "Terraform still tracks resources")
    _need(
        set(ctx.state.get("retire_ids", {})) == _addresses(ctx),
        "Incomplete VM lifecycle. Verify provider records by run name.",
    )
    _need(
        not previous.is_symlink()
        and hashlib.sha256(previous.read_bytes()).hexdigest()
        == ctx.state["retire_state_sha256"],
        "Retirement state changed",
    )
    # Refresh a read-only copy of the ORIGINAL IDs against the provider.
    # Never apply the readback plan, including on interrupted-cleanup retry.
    _tf(
        ctx,
        "plan",
        "-refresh-only",
        "-input=false",
        "-no-color",
        "-state=before-retirement.tfstate",
        "-out=readback.tfplan",
    )
    observed = json.loads(
        _tf(ctx, "show", "-json", "readback.tfplan"), object_pairs_hook=_object
    )
    _need(
        not observed.get("errored") and not observed.get("deferred_changes"),
        "Provider readback failed",
    )
    absent: dict[str, str] = {}
    for row in observed.get("resource_drift", []):
        change = row["change"]
        _need(
            change["actions"] == ["delete"]
            and change["after"] is None
            and row["address"] not in absent,
            "VM still visible",
        )
        absent[row["address"]] = change["before"]["id"]
    _need(
        absent == ctx.state["retire_ids"],
        "Provider has not confirmed all VM resources absent",
    )
    ctx.save(
        provider_absence_sha256=hashlib.sha256(records.canonical(absent)).hexdigest()
    )


def _doctl(ctx: Context, *args: str) -> str:
    return ctx.command(
        ["doctl", "compute", "droplet", *args, "--http-retry-max", "0"],
        timeout=ctx.timeout,
    )


def _droplet(ctx: Context) -> dict | None:
    current = json.loads(
        _doctl(ctx, "list", "--output", "json"), object_pairs_hook=_object
    )
    _need(isinstance(current, list), "Incomplete Droplet readback")
    rows = [
        row
        for row in current
        if row["name"] == ctx.name or row["id"] == ctx.state.get("droplet_id")
    ]
    if not rows:
        return None
    _need(len(rows) == 1, "Ambiguous Droplet identity")
    row = rows[0]
    _need(
        row["name"] == ctx.name
        and row["id"] == ctx.state.get("droplet_id")
        and row["vpc_uuid"] == ctx.config["target"]["vpc_uuid"],
        "Different Droplet in account",
    )
    return row


def _droplet_create(ctx: Context) -> str:
    t = ctx.config["target"]
    _need(_droplet(ctx) is None, "Droplet already exists")
    ctx.save(vm_requested=True)
    created = json.loads(
        _doctl(
            ctx,
            "create",
            ctx.name,
            "--region",
            t["region"],
            "--image",
            t["image"],
            "--size",
            t["size"],
            "--vpc-uuid",
            t["vpc_uuid"],
            "--ssh-keys",
            t["ssh_key_id"],
            "--enable-public-networking=false",
            "--enable-backups=false",
            "--droplet-agent=false",
            "--output",
            "json",
        ),
        object_pairs_hook=_object,
    )
    if isinstance(created, list):
        _need(len(created) == 1, "Expected one Droplet")
        created = created[0]
    _need(
        created["name"] == ctx.name
        and type(created["id"]) is int
        and created["id"] > 0,
        "Missing Droplet identity",
    )
    ctx.save(droplet_id=created["id"])
    deadline = time.monotonic() + ctx.timeout
    while time.monotonic() < deadline:
        row = _droplet(ctx)
        if row and row["status"] == "active":
            v4 = row["networks"]["v4"]
            _need(
                len(v4) == 1
                and v4[0]["type"] == "private"
                and not row["networks"]["v6"],
                "Expected a private-only Droplet",
            )
            return v4[0]["ip_address"]
        time.sleep(3)
    raise ValueError("Droplet did not start in time")


def _droplet_remove(ctx: Context) -> None:
    if not ctx.state.get("vm_requested"):
        return
    _need(
        ctx.state.get("droplet_id"),
        "Unknown create response. Verify the Droplet by run name.",
    )
    if _droplet(ctx):
        ctx.save(deletion_requested=True)
        _doctl(ctx, "delete", str(ctx.state["droplet_id"]), "--force")
    _need(
        ctx.state.get("deletion_requested"),
        "Cannot verify disappearance before deletion",
    )
    deadline = time.monotonic() + ctx.timeout
    while time.monotonic() < deadline:
        if _droplet(ctx) is None:
            return
        time.sleep(3)
    raise ValueError("Droplet deletion not yet confirmed")


def _disposable(ctx: Context) -> bool:
    return ctx.platform in _PAIRED and ctx.config.get("mode") == "disposable-ssh"


def _runtime(ctx: Context) -> bytes | None:
    if "runtime_archive" not in ctx.config:
        return None
    archived = Path(ctx.config["runtime_archive"])
    _need(
        archived.is_absolute()
        and archived.is_file()
        and not archived.is_symlink()
        and archived.stat().st_size < 128 << 20,
        "Expected a reviewed runtime archive",
    )
    payload = archived.read_bytes()
    _need(
        hashlib.sha256(payload).hexdigest() == ctx.config["runtime_sha256"],
        "Runtime digest mismatch",
    )
    return payload


def _remote(ctx: Context, command: str, stdin: bytes | None = None) -> str:
    _need(re.fullmatch("roplu-[a-f0-9]{16}", ctx.name), "Invalid run name")
    marker = ctx.state["session_marker"]
    _need(re.fullmatch("[a-f0-9]{32}", marker), "Invalid run marker")
    script = (
        f'set -eu; umask 077; test "$(id -u)" != 0; dir="$HOME/.{ctx.name}"; tag={marker}; '
        + command
    )
    return ctx.command(
        [
            "ssh",
            "-T",
            "-oBatchMode=yes",
            "-oStrictHostKeyChecking=yes",
            "-oForwardAgent=no",
            "-oClearAllForwardings=yes",
            "-oConnectTimeout=8",
            "--",
            peers._ssh_target(ctx.config["ssh"]),
            script,
        ],
        stdin=stdin,
        timeout=ctx.timeout,
    )


_OWNED = 'test -d "$dir" && test ! -L "$dir" && test ! -L "$dir/owner" && test "$(cat "$dir/owner")" = "$tag" || exit 1; cd "$dir"; '


def _send(ctx: Context, name: str, payload: bytes) -> None:
    sha = hashlib.sha256(payload).hexdigest()
    _remote(
        ctx, _OWNED + f"cat > {name}; echo '{sha}  {name}' | sha256sum -c -", payload
    )


def _stage_session(ctx: Context) -> None:
    """An operator-approved snapshot never enters a shared or permanent peer."""
    _need("session_marker" not in ctx.state, "A temporary SSH directory already exists")
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as pack:
        add_worker_files(pack, Path(__file__).resolve().parents[2])
        if not ctx.config.get("builtin"):
            snapshot = ctx.test.read_bytes()
            revision = workload.revision(
                workload.encode({"job.test.cjs": snapshot.decode()})
            )
            _need(
                hashlib.sha256(snapshot).hexdigest() == ctx.plan["test_sha256"],
                "Source differs from approved plan",
            )
            item_info = tarfile.TarInfo(
                "state/approved/" + revision[7:] + "/job.test.cjs"
            )
            item_info.size = len(snapshot)
            pack.addfile(item_info, io.BytesIO(snapshot))
    ctx.save(
        session_marker=secrets.token_hex(16),
        bundle_sha256=hashlib.sha256(archive.getvalue()).hexdigest(),
    )
    _remote(ctx, 'mkdir "$dir"; echo "$tag" > "$dir/owner"')
    _send(ctx, "peer.tgz", archive.getvalue())
    _remote(ctx, _OWNED + "tar -xzf peer.tgz")
    runtime = _runtime(ctx)
    if runtime:
        _send(ctx, "runtime.tgz", runtime)
        _remote(
            ctx,
            _OWNED
            + "mkdir runtime; tar -xzf runtime.tgz --strip-components=1 -C runtime",
        )


def _exchange(
    ctx: Context, db: Database, name: str, action: str, **kwargs: Any
) -> dict:
    if not _disposable(ctx):
        return peers.exchange(db, name, action, **kwargs)

    def transport(request: dict) -> dict:
        python = (
            "./runtime/bin/python3" if "runtime_archive" in ctx.config else "python3"
        )
        command = (
            python
            + """ -I -B -c 'import sys,pathlib; assert sys.version_info >= (3,12); sys.path.insert(0,str(pathlib.Path.cwd())); from roplu.link_worker import serve; serve(pathlib.Path.cwd() / "state")'"""
        )
        raw = _remote(ctx, _OWNED + command, records.canonical(request) + b"\n")
        _need(len(raw) <= peers.MAX_MESSAGE, "Invalid SSH response size")
        return json.loads(raw, object_pairs_hook=_object)

    return peers.exchange(db, name, action, transport=transport, **kwargs)


def _retire_session(ctx: Context) -> None:
    if not ctx.state.get("session_marker"):
        return
    if ctx.state.get("session_enrolled") and not ctx.state.get("session_revoked"):
        db, name = _controller(ctx)
        # A crash can separate the verified SQLite commit from journal.save.
        with db.read() as conn:
            revoked = peers._get(conn, "peer:" + name).get("revoked") is True
        if not revoked:
            view = _exchange(ctx, db, name, "revoke")
            _need(
                view["health"] == "REVOKED" and not view["pending"],
                "Peer still occupied",
            )
        ctx.save(session_revoked=True)
    # Target only the private directory created by this exact operation.
    _remote(
        ctx,
        'if test ! -e "$dir" && test ! -L "$dir"; then exit 0; fi; '
        + _OWNED
        + 'cd "$HOME"; rm -rf -- "$dir"',
    )
    _remote(ctx, 'test ! -e "$dir" && test ! -L "$dir"')
    ctx.save(session_absent=True)


def provision(ctx: Context) -> None:
    validate(ctx)
    _need(re.fullmatch(r"roplu-[0-9a-f]{16}", ctx.name), "Invalid session name")
    _need(
        not ctx.state.get("vm_requested"),
        "Inspect the original session before provisioning",
    )
    try:
        db, name = _controller(ctx)
        if _disposable(ctx):
            _stage_session(ctx)
            view = _exchange(
                ctx,
                db,
                name,
                "enroll",
                destination=ctx.config["ssh"],
                platform=ctx.platform,
            )
            ctx.save(session_enrolled=True)
        elif ctx.platform in _PAIRED:
            view = peers.exchange(db, name, "heartbeat")
        else:
            private = (
                _droplet_create(ctx) if ctx.platform == _DO else _terraform_create(ctx)
            )
            destination = ctx.config["user"] + "@" + _private(private)
            deadline = time.monotonic() + ctx.timeout
            while True:
                try:
                    view = peers.exchange(
                        db,
                        name,
                        "enroll",
                        destination=destination,
                        platform=ctx.platform,
                    )
                    break
                except peers.PeerError:
                    if time.monotonic() >= deadline:
                        raise ValueError(
                            "Private peer enrollment not confirmed"
                        ) from None
                    time.sleep(3)
        _need(view["eligible"] == 1, "Peer is not eligible")
    except (KeyError, AttributeError, IndexError, TypeError, OSError, sqlite3.Error):
        raise ValueError("Cannot verify private peer provisioning") from None


def remove(ctx: Context) -> None:
    """Never destroy a pre-existing host or revoke its pairing."""
    if ctx.state.get("host_cleanup_confirmed"):
        return
    try:
        if ctx.platform in _PAIRED:
            if ctx.state.get("source_revision") and not ctx.state.get("peer_terminal"):
                db, name = _controller(ctx)
                with db.read() as conn:
                    staged = conn.execute(
                        "SELECT 1 FROM settings WHERE key GLOB 'dispatch:*' AND json_extract(value,'$.task')=?",
                        (ctx.name,),
                    ).fetchone()
                if staged:
                    _db_result(ctx, db, name)
            if _disposable(ctx):
                _retire_session(ctx)
        elif ctx.platform == _DO:
            _droplet_remove(ctx)
        elif ctx.platform in _TF:
            _terraform_remove(ctx)
        else:
            raise ValueError("Unknown platform")
        ctx.save(host_cleanup_confirmed=True)
    except (KeyError, AttributeError, IndexError, TypeError, OSError, sqlite3.Error):
        raise ValueError("Host retirement could not be verified") from None
