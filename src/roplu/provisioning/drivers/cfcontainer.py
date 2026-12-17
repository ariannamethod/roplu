"""Private, signed RPC to a named Cloudflare Durable Object via a local binding."""

import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import time

from roplu.state.documents import _object
from roplu.provisioning.core import Context, digest
from roplu.evidence.records import canonical

SUPPORTED = ("cf-containers",)
PROFILE = "node-test-v1"
_KEY = "ROPLU_CONTAINER_SIGNING_KEY"
_LIMIT = 65536


def _need(ok: object) -> None:
    if not ok:
        raise ValueError("container scope or signed observation not confirmed")


def _test(ctx: Context) -> str:
    _need(not ctx.test.is_symlink() and ctx.test.is_file())
    with ctx.test.open("rb") as source:
        data = source.read(_LIMIT + 1)
    _need(0 < len(data) <= _LIMIT)
    _need(digest(data) == ctx.config["approved_sha256"] == ctx.plan["test_sha256"])
    return data.decode("utf-8")


def validate(ctx: Context) -> None:
    cfg = ctx.config
    _need(
        ctx.platform == "cf-containers"
        and set(cfg)
        == {
            "private_binding",
            "port",
            "key_sha256",
            "approved_sha256",
        }
    )
    _need(cfg["private_binding"] is True and 15 <= ctx.timeout <= 180)
    _need(type(cfg["port"]) is int and 1024 <= cfg["port"] <= 65535)
    for key in ("key_sha256", "approved_sha256"):
        _need(isinstance(cfg[key], str) and re.fullmatch("[a-f0-9]{64}", cfg[key]))
    _test(ctx)


def _key(ctx: Context) -> bytes:
    value = os.environ.get(_KEY, "")
    _need(re.fullmatch("[0-9a-f]{64}", value))
    data = bytes.fromhex(value)
    _need(hmac.compare_digest(digest(data), ctx.config["key_sha256"]))
    return data


def _sign(key: bytes, prefix: bytes, data: bytes) -> str:
    return hmac.new(key, prefix + b"\n" + data, hashlib.sha256).hexdigest()


def _call(ctx: Context, action: str) -> dict:
    key = _key(ctx)
    cfg = ctx.config
    _need(ctx.state["container_scope"] == digest(canonical(cfg)))
    data = dict(
        profile=PROFILE,
        run=ctx.name,
        claim=ctx.state["container_claim"],
        sha256=cfg["approved_sha256"],
        seconds=ctx.timeout,
        action=action,
        nonce=secrets.token_hex(16),
        issued=int(time.time()),
    )
    raw = canonical({**data, "source": _test(ctx) if action == "execute" else ""})
    # The local binding bridge forwards the bytes and authenticator, never the signing key.
    conn = http.client.HTTPConnection(
        "127.0.0.1", cfg["port"], timeout=ctx.timeout + 90
    )
    try:
        conn.request(
            "POST",
            "/v1/lease",
            raw,
            {
                "X-Roplu-Mac": _sign(key, b"request", raw),
                "Content-Type": "application/json",
            },
        )
        response = conn.getresponse()
        _need(response.status == 200)
        signed = response.getheader("X-Roplu-Mac", "")
        body = response.read(4097)
        _need(
            len(body) <= 4096
            and hmac.compare_digest(_sign(key, b"reply", body), signed)
        )
        doc = json.loads(body, object_pairs_hook=_object)
        _need(isinstance(doc, dict) and all(doc.get(k) == v for k, v in data.items()))
        _need(doc.get("running") is (action in ("start", "execute")))
        _need(doc.get("inspected") is True)
        return doc
    except (OSError, http.client.HTTPException, TypeError, UnicodeError):
        raise ValueError(
            "private container bridge unavailable or reply invalid"
        ) from None
    finally:
        conn.close()


def provision(ctx: Context) -> None:
    validate(ctx)
    _key(ctx)
    _need("container_claim" not in ctx.state)
    ctx.save(
        container_scope=digest(canonical(ctx.config)),
        container_claim=secrets.token_hex(16),
    )
    response = _call(ctx, "start")
    _need(response.get("phase") == "ready")
    ctx.save(container_ready=True)


def execute(ctx: Context) -> None:
    _need(
        ctx.state.get("container_ready")
        and not ctx.state.get("container_sent")
        and not ctx.state.get("container_removed")
    )
    ctx.save(container_sent=True)
    response = _call(ctx, "execute")
    _need(response.get("phase") == "finished" and type(response.get("exit")) is int)
    ctx.save(container_exit=response["exit"])
    _need(response["exit"] == 0)


def remove(ctx: Context) -> None:
    if "container_claim" not in ctx.state or ctx.state.get("container_removed"):
        return
    _need(_call(ctx, "remove").get("phase") == "closed")
    status = _call(ctx, "status")
    _need(status.get("phase") == "closed")
    ctx.save(container_removed=True, container_witness=digest(canonical(status)))
