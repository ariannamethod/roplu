"""One reviewed foreground Node test on a pre-existing Replit development App."""

import base64
import re
import secrets
from pathlib import Path

from roplu.provisioning.core import NAME, Context, digest

SUPPORTED = ("replit",)
_UUID = r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}"


def _require(ok: object) -> None:
    if not ok:
        raise ValueError("Replit operation or ownership unconfirmed")


def _target(ctx: Context) -> str:
    c = ctx.config
    _require(
        ctx.platform in SUPPORTED
        and NAME.fullmatch(ctx.name)
        and set(c) == {"runtime", "app", "host"}
        and c["runtime"] == "ssh"
        and isinstance(c["app"], str)
        and re.fullmatch(_UUID, c["app"])
        and isinstance(c["host"], str)
        and re.fullmatch(
            c["app"] + r"-[a-z0-9-]{1,26}\.[a-z0-9][a-z0-9-]{0,62}\.replit\.dev",
            c["host"],
        )
        and type(ctx.timeout) is int
        and 1 <= ctx.timeout <= 900
    )
    return c["app"] + "@" + c["host"]


def _source(ctx: Context) -> bytes:
    _require(ctx.test.is_file() and not ctx.test.is_symlink())
    with ctx.test.open("rb") as f:
        data = f.read(65537)
    _require(0 < len(data) <= 65536 and digest(data) == ctx.plan["test_sha256"])
    return data


def validate(ctx: Context) -> None:
    _target(ctx)
    _source(ctx)


# One directory per run. A late execute request must lock the same inode
# and consume the unique ready marker before it can spawn anything.
_REMOTE = """
import os, stat, hashlib, base64, subprocess, signal, shutil, fcntl
def require(ok):
    if not ok:
        raise RuntimeError("state mismatch")
def report(state):
    print(run, nonce, state, flush=True)
    raise SystemExit(0)

require(os.environ.get("REPL_ID") == app)
os.umask(0o077)
root = "/tmp/" + run
parent = os.stat(os.path.dirname(root))
mount = str(parent.st_dev) + "-" + str(parent.st_ino)
if witness:
    require(witness == mount)

if op == "create":
    require(shutil.which("node"))
    os.mkdir(root, 0o700)
if op == "absent":
    try:
        os.lstat(root)
    except FileNotFoundError:
        report("absent")
    report("present")

fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
st = os.fstat(fd)
require(os.path.samestat(st, os.lstat(root)))
require(st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) == 0o700)
os.fchdir(fd)
ready, active, passed, failed = [nonce + "." + s for s in ("ready","active","passed","failed")]
job = "job.test.cjs"
if op == "create":
    with open(ready, "xb"):
        pass
    report("ready-" + mount)
files = set(os.listdir("."))
if op == "execute":
    require(files == {ready})
    source = base64.b64decode(payload, validate=True)
    require(hashlib.sha256(source).hexdigest() == expected)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    os.rename(ready,active)
    with open(job,"xb") as f:
        f.write(source)
    child = subprocess.Popen([shutil.which("node"), "--permission", "--allow-fs-read="+root,
        "--test", "--test-timeout="+str(limit*1000), "--test-isolation=none", job], env={"HOME":root,"TMPDIR":root},
        start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    try:
        rc = child.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        os.killpg(child.pid, signal.SIGKILL)
        child.wait(timeout=5)
        rc = 124
    try:
        os.killpg(child.pid, 0)
    except ProcessLookupError:
        pass
    else:
        raise RuntimeError("group termination unconfirmed")
    state = passed if rc == 0 else failed
    os.rename(active,state)
    report(state.split(".")[-1])

require(op in ("inspect", "remove"))
if files == {ready}:
    marker = ready
elif files == {job, passed}:
    marker = passed
elif files == {job, failed}:
    marker = failed
else:
    raise RuntimeError("unconfirmed termination or foreign files")
require(all(stat.S_ISREG(os.lstat(p).st_mode) for p in files))
status = marker.split(".")[-1]
if op == "inspect":
    report(status + "-" + mount)
require(status == proof and os.path.samestat(st, os.lstat(root)))
if job in files:
    os.unlink(job)
os.unlink(marker)
os.rmdir(root)
report("removed")
"""


def _call(ctx: Context, op: str, source: bytes = b"") -> str:
    target = _target(ctx)
    nonce = ctx.state["replit_nonce"]
    _require(re.fullmatch("[a-f0-9]{32}", nonce))
    values = dict(
        op=op,
        app=ctx.config["app"],
        run=ctx.name,
        nonce=nonce,
        proof=ctx.state.get("termination"),
        witness=ctx.state.get("replit_mount"),
        limit=ctx.timeout,
        expected=ctx.plan["test_sha256"],
        payload=base64.b64encode(source).decode(),
    )
    # Parse the complete input before mutating anything. No test code in argv.
    body = "globals().update(" + repr(values) + ")\n" + _REMOTE
    stdin = ("exec(" + repr(body) + ")\n").encode()
    command = [
        "ssh",
        "-T",
        "-F",
        "/dev/null",
        "-p",
        "22",
        "-i",
        str(Path.home() / ".ssh/replit"),
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oIdentitiesOnly=yes",
        "-oUpdateHostKeys=no",
        "-oClearAllForwardings=yes",
        "-oForwardAgent=no",
        "-oConnectTimeout=10",
        "-oControlMaster=no",
        "-oControlPath=none",
        "-oGlobalKnownHostsFile=/dev/null",
        "-oUserKnownHostsFile=~/.ssh/known_hosts",
        target,
        "python3 -I -B -",
    ]
    out = ctx.command(
        command, stdin=stdin, timeout=(ctx.timeout + 25 if op == "execute" else 20)
    )
    prefix = f"{ctx.name} {nonce} "
    _require(out.startswith(prefix) and out.endswith("\n"))
    return out[len(prefix) : -1]


def provision(ctx: Context) -> None:
    validate(ctx)
    _require("replit_nonce" not in ctx.state)
    ctx.save(replit_nonce=secrets.token_hex(16))
    response = _call(ctx, "create")
    _require(re.fullmatch(r"ready-[0-9]+-[0-9]+", response))
    ctx.save(replit_ready=True, replit_mount=response.split("-", 1)[1])


def execute(ctx: Context) -> None:
    _require(
        ctx.state.get("replit_ready")
        and not ctx.state.get("dispatch_intent")
        and not ctx.state.get("delete_intent")
    )
    source = _source(ctx)
    ctx.save(dispatch_intent=True)
    status = _call(ctx, "execute", source)
    _require(status in ("passed", "failed"))
    ctx.save(termination=status)
    _require(status == "passed")


def remove(ctx: Context) -> None:
    if "replit_nonce" not in ctx.state:
        return
    if ctx.state.get("delete_intent"):
        presence = _call(ctx, "absent")
        if presence == "absent":
            return
        _require(presence == "present")
    proof, _, mount = _call(ctx, "inspect").partition("-")
    _require(re.fullmatch(r"[0-9]+-[0-9]+", mount))
    _require(
        proof in ("ready", "passed", "failed")
        and ctx.state.get("termination", proof) == proof
    )
    ctx.save(termination=proof, replit_mount=mount, delete_intent=True)
    _require(_call(ctx, "remove") == "removed")
    _require(_call(ctx, "absent") == "absent")
