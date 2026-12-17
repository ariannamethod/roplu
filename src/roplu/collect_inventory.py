"""Project one authorized list or export into a private Roplu inventory on stdout."""

import argparse
import hashlib
import http.client
import json
import os
import re
import selectors
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID

from roplu import platforms
from roplu.state.db import utcnow
from roplu.state.documents import _object
from roplu.evidence.records import canonical

# Explicit scope arguments. Only a fixed list operation is available per platform.
SCOPES = {
    "local": "",
    "nas": "",
    "debian": "",
    "aws-ec2": "region",
    "aws-ecs": "region cluster",
    "aws-lambda": "region",
    "gcp-compute": "project",
    "gcp-run": "project region",
    "gcp-services": "project region",
    "azure-vm": "subscription group",
    "azure-jobs": "subscription group",
    "azure-functions": "subscription group",
    "oci": "region compartment",
    "digitalocean": "",
    "github-actions": "owner repo",
    "github-codespaces": "",
    "pythonanywhere": "us-or-eu username",
    "pythonanywhere-always": "us-or-eu username",
    "render": "owner",
    "koyeb": "app",
    "northflank": "project",
    "railway": "",
    "huggingface": "author",
    "fly": "app",
    "cf-containers": "account",
    "cf-workers": "account",
    "cf-pages": "account",
    "vercel": "team",
    "netlify": "",
    "defang": "project",
    "prefect": "account-uuid workspace-uuid flow deployment",
}

_CF = {
    "cf-containers": "containers/applications",
    "cf-workers": "workers/workers",
    "cf-pages": "pages/projects",
}
_HTTP = {
    "render": ("api.render.com", "RENDER_API_KEY"),
    "northflank": ("api.northflank.com", "NORTHFLANK_API_TOKEN"),
    "vercel": ("api.vercel.com", "VERCEL_TOKEN"),
    "netlify": ("api.netlify.com", "NETLIFY_AUTH_TOKEN"),
    "prefect": ("api.prefect.cloud", "PREFECT_API_KEY"),
    **{name: ("api.cloudflare.com", "CLOUDFLARE_API_TOKEN") for name in _CF},
}
_PA = {"pythonanywhere": "schedule", "pythonanywhere-always": "always_on"}
_DOCKER = {"local", "nas", "debian"}


class Unavailable(ValueError):
    """Only a fixed public reason is exposed to the caller."""


def _reason(exc, live):
    if isinstance(exc, Unavailable):
        return exc.args[0]
    if live and isinstance(exc, FileNotFoundError):
        return "missing-client"
    if live and isinstance(exc, PermissionError):
        return "access"
    if live and isinstance(
        exc, (OSError, subprocess.TimeoutExpired, http.client.HTTPException)
    ):
        return "service"
    return "error"


def _check(value):
    if not value:
        raise ValueError("unexpected scope, pagination or inventory response")


def _decode(raw):
    _check(0 < len(raw) <= platforms.LIMIT)
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    if isinstance(doc, dict):
        _check(
            doc.get("success", True) is True
            and not any(doc.get(k) for k in ("error", "errors", "failures"))
        )
    return doc


def _values(key, data):
    _, _, path, identity = platforms.CATALOG[key]
    if isinstance(data, dict) and "schema" in data:
        _check(data["schema"] == "roplu.inventory.v1" and data["platform"] == key)
        path, identity = "resources", "id"
    if key == "aws-ecs" and isinstance(data, dict) and "taskArns" in data:
        _check("tasks" not in data)
        return platforms._collection(data, "taskArns")
    if key in {"koyeb", "railway", "defang", "digitalocean"} and isinstance(data, list):
        path = ""
    return [
        platforms._field(row, identity) for row in platforms._collection(data, path)
    ]


def _project(key, values):
    _check(len(values) <= 50000)
    ids = set()
    for value in values:
        _check(type(value) in (int, str))
        text = str(value)
        _check(1 <= len(text) <= 1024 and text.strip() and text.isprintable())
        # Separate domain per provider. Only opaque equality keys leave this process.
        digest = hashlib.sha256(canonical({"platform": key, "id": text})).hexdigest()
        _check(digest not in ids)
        ids.add(digest)
    result = canonical(
        {
            "schema": "roplu.inventory.v1",
            "platform": key,
            "resources": [{"id": item} for item in sorted(ids)],
            "quota_free": None,
        }
    )
    now = utcnow()
    platforms.normalize(key, result, now, now)
    return result


def from_export(key, raw):
    """Accept native complete exports and operator-managed ID projections."""
    data = _decode(raw)
    if isinstance(data, dict):
        _check(
            not any(
                data.get(k)
                for k in (
                    "NextToken",
                    "NextMarker",
                    "nextToken",
                    "nextLink",
                    "@odata.nextLink",
                )
            )
        )
        info = data.get("result_info", {})
        _check(
            not info.get("next_page_token")
            and info.get("page", 1) == 1
            and info.get("total_pages", 1) <= 1
        )
        _check(not data.get("pagination", {}).get("next"))
        if "schema" in data:
            now = utcnow()
            platforms.normalize(key, raw, now, now)
    values = _values(key, data)
    if isinstance(data, dict):
        for expected in (data.get("total_count"), info.get("total_count")):
            _check(expected is None or expected == len(values))
    return _project(key, values)


def _command(key, args):
    if key in _DOCKER:
        return [
            "docker",
            "--host",
            "unix:///var/run/docker.sock",
            "container",
            "ls",
            "--all",
            "--no-trunc",
            "--format",
            "{{.ID}}",
        ]
    if key.startswith("aws-"):
        service, call, query = {
            "aws-ec2": (
                "ec2",
                "describe-instances",
                "Reservations[].Instances[].InstanceId",
            ),
            "aws-ecs": ("ecs", "list-tasks", "taskArns"),
            "aws-lambda": ("lambda", "list-functions", "Functions[].FunctionArn"),
        }[key]
        options = {
            "aws-ec2": [
                "--filters",
                "Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down",
            ],
            "aws-ecs": ["--cluster", args[1]] if key == "aws-ecs" else [],
        }.get(key, [])
        return [
            "aws",
            service,
            call,
            "--region",
            args[0],
            *options,
            "--query",
            query,
            "--output",
            "json",
            "--no-cli-pager",
        ]
    if key == "gcp-compute":
        return [
            "gcloud",
            "compute",
            "instances",
            "list",
            "--project",
            args[0],
            "--format=json(id)",
            "--quiet",
        ]
    if key in ("gcp-run", "gcp-services"):
        kind = "jobs" if key == "gcp-run" else "services"
        return [
            "gcloud",
            "run",
            kind,
            "list",
            "--project",
            args[0],
            "--region",
            args[1],
            "--format=json(metadata.name)",
            "--quiet",
        ]
    if key.startswith("azure-"):
        kind = {
            "azure-vm": ["vm"],
            "azure-jobs": ["containerapp", "job"],
            "azure-functions": ["functionapp"],
        }[key]
        return [
            "az",
            *kind,
            "list",
            "--subscription",
            args[0],
            "--resource-group",
            args[1],
            "--query",
            "[].id",
            "--output",
            "json",
        ]
    if key == "oci":
        return [
            "oci",
            "compute",
            "instance",
            "list",
            "--region",
            args[0],
            "--compartment-id",
            args[1],
            "--all",
            "--query",
            """data[?"lifecycle-state"!='TERMINATED'].id""",
            "--output",
            "json",
        ]
    if key == "digitalocean":
        return ["doctl", "compute", "droplet", "list", "--output", "json"]
    if key in {"github-actions", "github-codespaces"}:
        endpoint = (
            "/user/codespaces"
            if key == "github-codespaces"
            else f"/repos/{args[0]}/{args[1]}/actions/runs"
        )
        return [
            "gh",
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            "--paginate",
            "--slurp",
            endpoint + "?per_page=100",
        ]
    if key == "fly":
        return ["fly", "machine", "list", "--app", args[0], "--json"]
    if key == "defang":
        return [
            "defang",
            "services",
            "--json",
            "--non-interactive",
            "--project-name",
            args[0],
        ]
    if key == "koyeb":
        return ["koyeb", "services", "list", "--app", args[0], "--output", "json"]
    if key == "railway":
        return ["railway", "service", "status", "--all", "--json"]
    if key == "huggingface":
        return [
            "hf",
            "spaces",
            "list",
            "--author",
            args[0],
            "--limit",
            "1000",
            "--format",
            "json",
        ]
    raise ValueError("no CLI collector")


def _run(argv):
    """Bound stdout and runtime. Never echo CLI diagnostics or invoke a shell."""
    # Leave other providers' authentication outside this CLI process.
    prefixes = {
        "docker": ("DOCKER_CONFIG",),
        "aws": ("AWS_",),
        "gcloud": ("CLOUDSDK_", "GOOGLE_APPLICATION_CREDENTIALS"),
        "az": ("AZURE_",),
        "oci": ("OCI_",),
        "doctl": ("DIGITALOCEAN_", "DOCTL_"),
        "gh": ("GH_", "GITHUB_TOKEN"),
        "fly": ("FLY_",),
        "koyeb": ("KOYEB_",),
        "defang": ("DEFANG_",),
        "railway": ("RAILWAY_",),
        "hf": ("HF_",),
    }.get(argv[0], ())
    names = {
        "PATH",
        "HOME",
        "USER",
        "LANG",
        "LC_ALL",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
    }
    env = {
        key: os.environ[key]
        for key in os.environ
        if key in names or key.startswith(prefixes)
    }
    for name in list(env):
        if "ENDPOINT" in name or "API_URL" in name or name.endswith("_HOST"):
            del env[name]
    env.update(
        {
            "AZURE_EXTENSION_USE_DYNAMIC_INSTALL": "no",
            "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS": "true",
            "AWS_EC2_METADATA_DISABLED": "true",
            "AWS_CLI_AUTO_PROMPT": "off",
            "GH_PROMPT_DISABLED": "1",
            "GH_PAGER": "cat",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_ENDPOINT": "https://huggingface.co",
            "CLOUDSDK_CORE_DISABLE_PROMPTS": "1",
        }
    )
    deadline = time.monotonic() + 45
    buf = bytearray()
    with subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
    ) as proc:
        try:
            with selectors.DefaultSelector() as watch:
                watch.register(proc.stdout, selectors.EVENT_READ)
                while watch.select(max(0, deadline - time.monotonic())):
                    block = os.read(proc.stdout.fileno(), 65536)
                    if not block:
                        break
                    buf.extend(block)
                    _check(len(buf) <= platforms.LIMIT and time.monotonic() < deadline)
                else:
                    raise TimeoutError
            _check(proc.wait(timeout=max(0, deadline - time.monotonic())) == 0)
        finally:
            if proc.poll() is None:
                proc.kill()
    return bytes(buf)


def _cli_values(key, args):
    raw = _run(_command(key, args))
    if key in _DOCKER:
        rows = raw.decode("ascii").splitlines()
        _check(all(re.fullmatch("[0-9a-f]{64}", v) for v in rows))
        return rows
    data = _decode(raw)
    if key.startswith(("aws-", "azure-")) or key == "oci":
        _check(isinstance(data, list))
        return data
    if key in {"github-actions", "github-codespaces"}:
        _check(isinstance(data, list) and data)
        ids = [item for page in data for item in _values(key, page)]
        _check(all(page["total_count"] == len(ids) for page in data))
        return ids
    if key == "digitalocean" and isinstance(data, list):
        data = {"droplets": data}
    values = _values(key, data)
    if key == "huggingface":
        _check(
            len(values) < 1000
            and all(str(v).lower().startswith(args[0].lower() + "/") for v in values)
        )
    if isinstance(data, dict):
        _check(data.get("total", len(values)) == len(values) and not data.get("next"))
    return values


def _get(host, path, variable, scheme):
    token = os.environ.get(variable, "")
    if not token:
        raise Unavailable("not-configured")
    _check(
        token
        and token.isascii()
        and token.isprintable()
        and not any(c.isspace() for c in token)
    )
    conn = http.client.HTTPSConnection(host, timeout=15)
    try:
        conn.request(
            "GET",
            path,
            headers={
                "Authorization": scheme + " " + token,
                "Accept": "application/json",
            },
        )
        with conn.getresponse() as reply:
            if reply.status in (401, 403):
                raise Unavailable("access")
            if reply.status == 429 or 500 <= reply.status <= 599:
                raise Unavailable("service")
            _check(
                reply.status == 200
                and reply.headers.get_content_type() == "application/json"
            )
            raw = reply.read(platforms.LIMIT + 1)
            _check(0 < len(raw) <= platforms.LIMIT)
            if reply.length is not None:
                _check(reply.length == 0)
            return raw
    finally:
        conn.close()


def _pages(key, args):
    """Follow only explicit page numbers and escaped cursor data on a fixed host."""
    if key in _PA:
        region, user = args
        host = {"us": "www.pythonanywhere.com", "eu": "eu.pythonanywhere.com"}[region]
        path = f"/api/v0/user/{user}/{_PA[key]}/"
        return _values(
            key, _decode(_get(host, path, "PYTHONANYWHERE_API_TOKEN", "Token"))
        )
    host, auth = _HTTP[key]
    params = {}
    if key in _CF:
        _check(re.fullmatch("[0-9a-fA-F]{32}", args[0]))
        path = f"/client/v4/accounts/{args[0]}/{_CF[key]}"
    elif key == "prefect":
        account, workspace, flow, deploy = args
        path = f"/api/accounts/{UUID(account)}/workspaces/{UUID(workspace)}/deployments/name/{flow}/{deploy}"
        return _values(key, [_decode(_get(host, path, auth, "Bearer"))])
    elif key == "netlify":
        path = "/api/v1/sites"
        params = {"per_page": 100}
    elif key == "northflank":
        path = f"/v1/projects/{args[0]}/services"
        params = {"per_page": 50}
    elif key == "render":
        path = "/v1/services"
        params = {"ownerId": args[0], "limit": 100}
    elif key == "vercel":
        path = "/v10/projects"
        params = {"teamId": args[0], "limit": 100}
    else:
        raise ValueError("unsupported endpoint")
    values = []
    total = 0
    expected = None
    seen = set()
    deadline = time.monotonic() + 60
    for count in range(1, 101):
        if key in ("cf-workers", "cf-pages", "netlify", "northflank"):
            params["page"] = count
        target = path + ("?" + urlencode(params) if params else "")
        _check(target not in seen and time.monotonic() < deadline)
        seen.add(target)
        raw = _get(host, target, auth, "Bearer")
        total += len(raw)
        _check(total <= platforms.LIMIT)
        data = _decode(raw)
        rows = _values(key, data)
        values.extend(rows)
        _check(len(values) <= 50000)
        if key in _CF:
            _check(data["success"] is True)
            info = data["result_info"]
            if key == "cf-containers":
                cursor = info.get("next_page_token")
                if not cursor:
                    return values
                _check(isinstance(cursor, str) and len(cursor) <= 2048)
                params["page_token"] = cursor
            else:
                _check(
                    info["page"] == count and info.get("count", len(rows)) == len(rows)
                )
                if expected is None:
                    expected = info["total_count"]
                _check(info["total_count"] == expected and len(values) <= expected)
                # Workers can report total_count without total_pages.
                _check(type(expected) is int and 0 <= expected <= 50000)
                pages = info.get("total_pages")
                if pages is not None:
                    _check(type(pages) is int and pages >= 0)
                    _check((count >= pages) == (len(values) == expected))
                if len(values) == expected:
                    return values
                _check(rows)
        elif key == "vercel":
            cursor = data["pagination"]["next"]
            if cursor is None:
                return values
            _check(type(cursor) is int and cursor > 0)
            params["until"] = cursor
        elif key == "render":
            if len(rows) < params["limit"]:
                return values
            cursor = data[-1]["cursor"]
            _check(isinstance(cursor, str) and 0 < len(cursor) <= 2048)
            params["cursor"] = cursor
        elif len(rows) < params["per_page"]:
            return values
    raise ValueError("incomplete provider pagination")


def acquire(key, args):
    if key not in SCOPES or len(args) != len(SCOPES[key].split()):
        raise Unavailable("not-configured")
    _check(all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,254}", s) for s in args))
    values = _pages(key, args) if key in _HTTP or key in _PA else _cli_values(key, args)
    return _project(key, values)


COLLECTION_ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    RecursionError,
    OSError,
    http.client.HTTPException,
    subprocess.SubprocessError,
)


def refresh(db, platform: str, scope: list[str]) -> dict:
    """One explicit provider read, with a stable failure indicator on error."""
    observed = utcnow()
    try:
        projection = acquire(platform, scope)
    except COLLECTION_ERRORS as exc:
        return platforms.unavailable(db, platform, _reason(exc, True), observed)
    return platforms.ingest(db, platform, projection, observed)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("platform", choices=platforms.CATALOG)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="authorize one provider read")
    mode.add_argument(
        "--export", type=Path, help="complete provider JSON or - for stdin"
    )
    parser.add_argument(
        "--scope",
        nargs="+",
        default=[],
        help="ordered scope IDs from docs/collect-inventory.md",
    )
    parser.add_argument(
        "--error-json", action="store_true", help="write a sanitized failure to stderr"
    )
    args = parser.parse_args()
    observed = utcnow()
    try:
        if args.live:
            result = acquire(args.platform, args.scope)
        else:
            _check(not args.scope)
            path = args.export
            if str(path) == "-":
                raw = sys.stdin.buffer.read(platforms.LIMIT + 1)
            else:
                _check(not path.is_symlink() and path.is_file())
                with path.open("rb") as stream:
                    raw = stream.read(platforms.LIMIT + 1)
            result = from_export(args.platform, raw)
        sys.stdout.buffer.write(result + b"\n")
        return 0
    except COLLECTION_ERRORS as exc:
        reason = _reason(exc, args.live)
        if args.error_json:
            print(
                json.dumps(
                    {
                        "platform": args.platform,
                        "observed_at": observed,
                        "reason": reason,
                    }
                ),
                file=sys.stderr,
            )
        else:
            print(
                f"Inventory unavailable ({reason}). No snapshot emitted.",
                file=sys.stderr,
            )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
