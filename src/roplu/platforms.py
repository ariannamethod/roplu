"""Read-only platform inventory. Observed infrastructure never grants execution."""

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from roplu.workers import health
from roplu.state.db import Database, utcnow
from roplu.state.documents import _object
from roplu.evidence.records import canonical

# key -> display, lifecycle, collection path in an operator export, identity path
CATALOG = {
    "local": ("Local Docker", "host", "", "Id"),
    "nas": ("NAS Docker", "host", "", "Id"),
    "debian": ("Debian Linux", "host", "", "Id"),
    "aws-ec2": ("Amazon EC2", "host", "Reservations.Instances", "InstanceId"),
    "aws-ecs": ("Amazon ECS", "job", "tasks", "taskArn"),
    "aws-lambda": ("AWS Lambda", "function", "Functions", "FunctionArn"),
    "gcp-compute": ("Google Compute Engine", "host", "", "id"),
    "gcp-run": ("Cloud Run Jobs", "job", "", "metadata.name"),
    "gcp-services": ("Cloud Run Services", "service", "", "metadata.name"),
    "azure-vm": ("Azure Virtual Machines", "host", "", "id"),
    "azure-jobs": ("Azure Container Apps Jobs", "job", "", "id"),
    "azure-functions": ("Azure Functions", "function", "", "id"),
    "oci": ("Oracle Cloud Compute", "host", "data", "id"),
    "digitalocean": ("DigitalOcean Droplets", "host", "droplets", "id"),
    "github-codespaces": ("GitHub Codespaces", "workspace", "codespaces", "name"),
    "replit": ("Replit", "workspace", "services", "id"),
    "github-actions": ("GitHub Actions", "job", "workflow_runs", "id"),
    "pythonanywhere": ("PythonAnywhere scheduled tasks", "job", "", "id"),
    "pythonanywhere-always": ("PythonAnywhere always-on tasks", "service", "", "id"),
    "render": ("Render", "service", "", "service.id"),
    "koyeb": ("Koyeb", "service", "services", "id"),
    "northflank": ("Northflank", "service", "data.services", "id"),
    "railway": ("Railway services", "service", "services", "id"),
    "huggingface": ("Hugging Face Spaces", "service", "", "id"),
    "fly": ("Fly Machines", "service", "", "id"),
    "cf-containers": ("Cloudflare Containers", "service", "result", "id"),
    "cf-workers": ("Cloudflare Workers", "edge", "result", "id"),
    "cf-pages": ("Cloudflare Pages", "site", "result", "id"),
    "deno": ("Deno Deploy", "edge", "", "id"),
    "vercel": ("Vercel projects", "site", "projects", "id"),
    "netlify": ("Netlify sites", "site", "", "id"),
    "defang": ("Defang", "deployment", "services", "name"),
    "prefect": ("Prefect deployments", "schedule", "", "id"),
}
HOSTS = tuple(k for k, v in CATALOG.items() if v[1] == "host" and k != "local")
LIMIT = 8 << 20
REASONS = ("access", "missing-client", "not-configured", "service", "error")


def _field(obj: Any, path: str) -> Any:
    for key in path.split("."):
        if not isinstance(obj, dict) or key not in obj:
            raise ValueError("expected export field")
        obj = obj[key]
    return obj


def _collection(data: Any, path: str) -> list:
    if not path:
        if not isinstance(data, list):
            raise ValueError("expected inventory array")
        return data
    if path == "Reservations.Instances":
        return [
            vm
            for group in _collection(data, "Reservations")
            for vm in _collection(group, "Instances")
        ]
    return _collection(_field(data, path), "")


def normalize(platform: str, raw: bytes, now: str, observed_at: str) -> dict[str, Any]:
    """Import a single scoped snapshot, retaining counts and a set digest only."""
    if platform not in CATALOG or not 0 < len(raw) <= LIMIT:
        raise ValueError("unsupported or oversized export")
    if health.evaluate(observed_at, "OK", now=now, ttl_s=900) == "UNKNOWN":
        raise ValueError("use an observed UTC timestamp")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except RecursionError:
        raise ValueError("nested document") from None
    _, _, path, key = CATALOG[platform]
    source = "export"
    quota = None
    if isinstance(data, dict) and "schema" in data:
        if (
            set(data) != {"schema", "platform", "resources", "quota_free"}
            or data["schema"] != "roplu.inventory.v1"
            or data["platform"] != platform
        ):
            raise ValueError("bad projection")
        path, key, source = "resources", "id", "projection"
        quota = data["quota_free"]
        if quota is not None and (
            type(quota) is not int or not 0 <= quota <= 2**31 - 1
        ):
            raise ValueError("invalid quota")
    elif isinstance(data, dict) and (
        data.get("success", True) is not True or data.get("errors") or data.get("error")
    ):
        raise ValueError("unsuccessful export")
    rows = _collection(data, path)
    if isinstance(data, dict) and source == "export":
        info = data.get("result_info", {})
        pagination = data.get("pagination", {})
        if (
            not isinstance(info, dict)
            or not isinstance(pagination, dict)
            or pagination.get("next")
            or info.get("next_page_token")
            or info.get("page", 1) != 1
            or info.get("total_pages", 1) not in (0, 1)
            or data.get("total_count", len(rows)) != len(rows)
            or info.get("total_count", len(rows)) != len(rows)
            or any(
                data.get(k)
                for k in (
                    "NextToken",
                    "NextMarker",
                    "nextToken",
                    "nextLink",
                    "@odata.nextLink",
                    "failures",
                )
            )
        ):
            raise ValueError("incomplete inventory")
    if len(rows) > 50000:
        raise ValueError("inventory too large")
    ids = set()
    for row in rows:
        value = _field(row, key)
        if (
            type(value) not in (str, int)
            or not 1 <= len(str(value)) <= 1024
            or not str(value).isprintable()
            or not str(value).strip()
        ):
            raise ValueError("bad resource identity")
        if str(value) in ids:
            raise ValueError("duplicate resource")
        ids.add(str(value))
    return {
        "observed_at": datetime.fromisoformat(observed_at).isoformat(),
        "source": source,
        "resources": len(ids),
        "quota_free": quota,
        "digest": hashlib.sha256(
            canonical({"platform": platform, "ids": sorted(ids), "quota": quota})
        ).hexdigest(),
    }


def ingest(db: Database, platform: str, raw: bytes, at: str) -> dict:
    return _save(db, platform, normalize(platform, raw, utcnow(), at))


def unavailable(db: Database, platform: str, reason: str, at: str) -> dict:
    """A failed observation supersedes old capacity. Never persist vendor errors."""
    if (
        platform not in CATALOG
        or reason not in REASONS
        or health.evaluate(at, "OK", now=utcnow(), ttl_s=900) == "UNKNOWN"
    ):
        raise ValueError("invalid failure observation")
    return _save(
        db,
        platform,
        {
            "observed_at": datetime.fromisoformat(at).isoformat(),
            "source": "collector",
            "reason": reason,
            "resources": None,
            "quota_free": None,
        },
    )


def _save(db: Database, platform: str, state: dict) -> dict:
    key = "inventory:" + platform
    with db.write() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row:
            old = json.loads(row[0])
            previous = datetime.fromisoformat(old["observed_at"])
            incoming = datetime.fromisoformat(state["observed_at"])
            if incoming < previous or (incoming == previous and old != state):
                raise ValueError("snapshot older than inventory")
        conn.execute(
            "INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(state)),
        )
    return {"id": platform, **state}


def summary(
    conn: sqlite3.Connection, now: str, peers: list[dict], eligible: int, slots: int
) -> list[dict]:
    imported = {
        k[10:]: json.loads(v)
        for k, v in conn.execute(
            "SELECT key,value FROM settings WHERE key LIKE 'inventory:%'"
        )
    }
    result = []
    for key, (label, kind, _, _) in CATALOG.items():
        item = imported.get(key, {})
        stamp = item.get("observed_at")
        fresh = health.evaluate(stamp, "OK", now=now, ttl_s=900) == "OK"
        status = ("observed" if fresh else "stale") if item else "unconnected"
        source = item.get("source")
        resources = item.get("resources")
        reason = item.get("reason")
        if reason:
            status = "unavailable"
        count = 0
        active = [p for p in peers if p["platform"] == key and p["health"] != "REVOKED"]
        if key == "local" and slots:
            count = eligible
            status, source, stamp, resources = (
                "observed",
                "registry",
                conn.execute("SELECT max(heartbeat_at) FROM workers").fetchone()[0],
                slots,
            )
        elif active:
            count = sum(p["eligible"] for p in active)
            status = (
                "verified"
                if any(p["health"] in ("OK", "DRAINED") for p in active)
                else "stale"
            )
            source = "peer"
            stamp = max(
                (p["last_seen"] for p in active if p["last_seen"]), default=None
            )
            resources = len(active)
        result.append(
            {
                "id": key,
                "label": label,
                "kind": kind,
                "status": status,
                "observed_at": stamp,
                "source": source,
                "reason": reason if status == "unavailable" else None,
                "resources": resources,
                "eligible": count,
                "quota_free": item.get("quota_free")
                if fresh and status == "observed" and source != "registry"
                else None,
            }
        )
    return result


def parser(commands: Any) -> None:
    inventory = commands.add_parser(
        "inventory", help="inspect providers or import a read-only resource snapshot"
    )
    actions = inventory.add_subparsers(dest="action", required=True)
    from roplu import collect_inventory

    actions.add_parser("list")
    refresh = actions.add_parser(
        "refresh", help="read one authorized provider and update its inventory"
    )
    refresh.add_argument("platform", choices=collect_inventory.SCOPES)
    refresh.add_argument(
        "--scope",
        nargs="+",
        default=[],
        help="ordered scope IDs from docs/collect-inventory.md",
    )
    refresh.add_argument(
        "--live", action="store_true", required=True, help="authorize a provider read"
    )

    show = actions.add_parser("show")
    show.add_argument("platform", choices=CATALOG)
    failed = actions.add_parser(
        "unavailable",
        help="record a failed observation without asserting zero resources",
    )
    failed.add_argument("platform", choices=CATALOG)
    failed.add_argument("--reason", choices=REASONS, required=True)
    failed.add_argument(
        "--observed-at", required=True, help="ISO 8601 timestamp including offset"
    )
    add = actions.add_parser("import")
    add.add_argument("platform", choices=CATALOG)
    add.add_argument("file", type=Path, help="provider JSON or - for stdin")
    add.add_argument(
        "--observed-at", required=True, help="ISO 8601 timestamp including offset"
    )


def command(db: Database, args: argparse.Namespace, ttl_s: int) -> dict:
    from roplu.api.views import overview

    if args.action == "refresh":
        from roplu import collect_inventory

        return collect_inventory.refresh(db, args.platform, args.scope)
    if args.action == "unavailable":
        return unavailable(db, args.platform, args.reason, args.observed_at)
    if args.action == "import":
        if str(args.file) == "-":
            raw = sys.stdin.buffer.read(LIMIT + 1)
        else:
            if args.file.is_symlink() or not args.file.is_file():
                raise ValueError("expected regular file")
            with args.file.open("rb") as f:
                raw = f.read(LIMIT + 1)
        return ingest(db, args.platform, raw, args.observed_at)
    rows = overview(db, ttl_s)["platforms"]
    if args.action == "show":
        return next(row for row in rows if row["id"] == args.platform)
    return {"platforms": rows}
