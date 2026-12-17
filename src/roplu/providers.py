"""Operator-only one-shot provisioning. No HTTP, MCP or inventory activation path."""

from __future__ import annotations
import argparse
import importlib
import json
import os
import re
import secrets
import signal
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any
from roplu import platforms
from roplu.state import locking
from roplu.provisioning import guest as provider_guest, profiles
from roplu.state.documents import load_object
from roplu.provisioning.core import Context, NAME, check_config, digest, write
from roplu.evidence.records import canonical

MODULES = (
    "local",
    "hosts",
    "cloud",
    "apps",
    "edge",
    "github",
    "sandboxes",
    "cfcontainer",
    "replit",
    "defang",
)
ISLAND = ("aws-ec2", "gcp-compute", "oci")


def driver(platform: str, config: dict[str, Any]) -> ModuleType:
    if platform not in platforms.CATALOG:
        raise ValueError("unknown platform")
    if config.get("mode") in ("isolated-python", provider_guest.MODE):
        if platform not in ISLAND:
            raise ValueError("no isolated mode here")
        return importlib.import_module(".provisioning.drivers.island", __package__)
    for suffix in MODULES:
        module = importlib.import_module(".provisioning.drivers." + suffix, __package__)
        if platform in module.SUPPORTED:
            return module
    raise ValueError("no execution adapter for this inventory entry")


def _kind(config: dict) -> str:
    if config.get("mode") == provider_guest.MODE:
        return "mission"
    return "python" if config.get("mode") == "isolated-python" else "node"


def prepare(
    platform: str,
    config: dict[str, Any],
    test: Path,
    timeout: int,
    key: str,
    assignment: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bytes]:
    if (
        type(timeout) is not int
        or not 15 <= timeout <= 900
        or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", key)
    ):
        raise ValueError("invalid timeout or operation key")
    check_config(config)
    json.dumps(config, allow_nan=False)
    if test.is_symlink() or not test.is_file():
        raise ValueError("expected one approved regular test file")
    with test.open("rb") as stream:
        data = stream.read(262145)
    if not 0 < len(data) <= 262144:
        raise ValueError("invalid workload size")
    data.decode("utf-8")
    mod = driver(platform, config)
    kind = _kind(config)
    if platform in ("cf-workers", "cf-pages", "netlify") and config.get("runtime") in (
        "local",
        "workflow",
    ):
        kind = "edge-js"
    if kind == "python":
        compile(data, "job.py", "exec")
    plan = dict(
        schema="roplu.provider-plan.v1",
        key=key,
        platform=platform,
        timeout=timeout,
        kind=kind,
        execution=_execution(platform, config),
        config_sha256=digest(canonical(config)),
        test_sha256=digest(data),
        assignment_sha256=digest(canonical(assignment))
        if assignment is not None
        else None,
    )
    plan.update(profiles.resolve(platform, config))
    if kind == "mission":
        task = provider_guest.mission(data)
        if (
            not assignment
            or assignment.get("stage") != task["stage"]
            or assignment.get("workflow") != "disaster-recovery-drill"
        ):
            raise ValueError(
                "guest agent requires the matching disaster recovery assignment"
            )
        plan["agent"] = provider_guest.profile(platform, config.get("address"))
    if kind in ("python", "mission") and config.get("output") == "json":
        plan["output"] = "provider-visible-json"
    if assignment is not None:
        if (
            assignment.get("schema") != "roplu.assignment.v1"
            or assignment.get("mode") != "reference-only"
            or assignment.get("input_revision") != "sha256:" + digest(data)
            or assignment.get("task_id") != key
        ):
            raise ValueError("assignment does not describe the exact task and file")
    with tempfile.TemporaryDirectory() as root:
        path = Path(root)
        staged = path / (
            "mission.json"
            if kind == "mission"
            else "job.py"
            if kind == "python"
            else "job.test.cjs"
        )
        write(staged, data)
        mod.validate(
            Context(
                platform, "roplu-" + "0" * 16, config, path, staged, timeout, plan=plan
            )
        )
    return plan, data


def _receipt(ctx: Context) -> None:
    if ctx.result == "passed" and ctx.config.get("output") == "json":
        from roplu.provisioning.output import verified

        result = verified(ctx)
        if ctx.config.get("mode") == provider_guest.MODE:
            provider_guest.verify(ctx, result)
    target = ctx.directory / "receipt.json"
    body = canonical(ctx.receipt())
    if target.is_symlink():
        raise ValueError("unexpected receipt link")
    if target.exists():
        if target.read_bytes() != body:
            raise ValueError("previous receipt differs")
    else:
        write(target, body)


def settle(ctx: Context, module: ModuleType) -> None:
    if ctx.phase == "closed":
        _receipt(ctx)
        return
    if ctx.phase != "prepared":
        ctx.phase = "removing"
        try:
            ctx.save()
        finally:
            try:
                module.remove(ctx)
            except BaseException as exc:
                ctx.phase = "hold"
                ctx.cleanup_failure = type(exc).__name__
                ctx.save()
                raise
    ctx.phase = "closed"
    ctx.cleanup_failure = None
    ctx.save()
    _receipt(ctx)


def _check_home(home: Path) -> None:
    if (
        home.is_symlink()
        or not home.is_dir()
        or home.stat().st_mode & 0o077
        or home.stat().st_uid != os.getuid()
    ):
        raise ValueError("expected private provider home")


def launch(
    home: Path, plan: dict[str, Any], config: dict[str, Any], data: bytes, approval: str
) -> Context:
    if (
        digest(canonical(plan)) != approval
        or not profiles.matches(plan, config)
        or plan.get("execution") != _execution(plan["platform"], config)
        or (plan["kind"] if plan["kind"] != "edge-js" else "node") != _kind(config)
        or config.get("mode") == provider_guest.MODE
        and (
            plan.get("agent")
            != provider_guest.profile(plan["platform"], config.get("address"))
            or not plan.get("assignment_sha256")
        )
        or plan.get("output")
        != (
            "provider-visible-json"
            if config.get("mode") in ("isolated-python", provider_guest.MODE)
            and config.get("output") == "json"
            else None
        )
        or plan["test_sha256"] != digest(data)
        or plan["config_sha256"] != digest(canonical(config))
    ):
        raise ValueError("review the exact plan first")
    mod = driver(plan["platform"], config)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_home(home)
    # Persist a single-use key. An ambiguous launch can only be inspected or cleaned.
    key = digest(canonical(dict(platform=plan["platform"], key=plan["key"])))
    with locking.exclusive(home, key[:32]):
        pointer = home / (key + ".run")
        if pointer.is_symlink():
            raise ValueError("unexpected run key link")
        if pointer.exists():
            ref = pointer.read_text()
            if not NAME.fullmatch(ref):
                raise ValueError("invalid run reference")
            old = Context.read(home / ref)
            if old.plan != plan:
                raise ValueError("key already used with other inputs")
            if old.phase == "closed":
                _receipt(old)
            return old
        name = "roplu-" + secrets.token_hex(8)
        path = home / name
        path.mkdir(mode=0o700)
        test = path / (
            "mission.json"
            if plan["kind"] == "mission"
            else "job.py"
            if plan["kind"] == "python"
            else "job.test.cjs"
        )
        write(test, data)
        ctx = Context(
            plan["platform"], name, config, path, test, plan["timeout"], plan=plan
        )
        mod.validate(ctx)
        ctx.save()
        write(pointer, name.encode())
        print(
            f"Run {name} · retain the provider home for recovery",
            file=sys.stderr,
            flush=True,
        )
        try:
            ctx.phase = "provisioning"
            ctx.save()
            if ctx.test.is_symlink() or ctx.test.read_bytes() != data:
                raise ValueError("staged bytes changed")
            mod.provision(ctx)
            ctx.phase = "executing"
            ctx.save()
            if ctx.test.is_symlink() or ctx.test.read_bytes() != data:
                raise ValueError("staged bytes changed")
            mod.execute(ctx)
            ctx.result = "passed"
        except Exception as exc:
            # A missing reply is not a negative test result.
            ctx.failure = type(exc).__name__
            ctx.save()
        finally:
            settle(ctx, mod)
        return ctx


def cleanup(home: Path, name: str) -> Context:
    if not NAME.fullmatch(name):
        raise ValueError("invalid run name")
    _check_home(home)
    prior = Context.read(home / name)
    key = digest(canonical(dict(platform=prior.platform, key=prior.plan["key"])))
    with locking.exclusive(home, key[:32]):
        pointer = home / (key + ".run")
        if pointer.is_symlink() or pointer.read_text() != name:
            raise ValueError("run key mismatch")
        ctx = Context.read(home / name)
        settle(ctx, driver(ctx.platform, ctx.config))
        return ctx


# State exactly which path was exercised. A local rehearsal never qualifies a hosted API.
_PROFILES = {
    "local": ("docker", "local-docker"),
    "prefect": ("ephemeral-flow", "local-flow-and-docker"),
    "nas": ("ssh-peer", "live-ssh-docker"),
    "debian": ("ssh-peer", "local-docker-under-qemu"),
    "aws-ec2": ("terraform-ssh", "live-isolated-python"),
    "gcp-compute": ("terraform-ssh", "live-isolated-python"),
    "oci": ("terraform-ssh", "live-isolated-python"),
    "azure-vm": ("terraform-ssh", "contract-only"),
    "digitalocean": ("droplet-ssh", "contract-only"),
    "cf-workers": ("local", "local-workerd"),
    "cf-pages": ("local", "local-workerd"),
    "netlify": ("local", "local-esbuild-node"),
    "cf-containers": ("private-binding", "local-workerd-simulated-container"),
    "defang": ("compose-local", "local-compose"),
    "replit": ("existing-app-ssh", "contract-only"),
    "deno": ("sandbox", "contract-only"),
    "vercel": ("sandbox", "contract-only"),
}


def _execution(platform: str, config: dict[str, Any]) -> dict[str, str]:
    profile, _ = _PROFILES.get(platform, (platform, "contract-only"))
    if config.get("mode") in ("isolated-python", provider_guest.MODE):
        profile = config["mode"]
    if platform == "cf-workers" and config.get("runtime") == "workflow":
        profile = "workflow"
    if platform in {"nas", "debian", "replit"}:
        scope = "existing-host"
    elif platform in {"prefect", "local", "defang", "netlify", "cf-pages"} or (
        platform == "cf-workers" and profile == "local"
    ):
        scope = "local"
    else:
        scope = "provider"
    return {"scope": scope, "profile": profile}


def catalog() -> list[dict[str, Any]]:
    out = []
    for platform, (title, kind, *_) in platforms.CATALOG.items():
        mod = driver(platform, {})
        primary, evidence = _PROFILES.get(platform, (platform, "contract-only"))
        modes = [primary]
        if platform in ISLAND:
            modes.extend(("isolated-python", provider_guest.MODE))
        if platform == "cf-workers":
            modes.append("workflow")
        out.append(
            dict(
                platform=platform,
                title=title,
                kind=kind,
                adapter=mod.__name__.rsplit(".", 1)[-1],
                modes=modes,
                evidence=evidence,
                local_only=platform
                in {"local", "prefect", "cf-pages", "netlify", "defang"},
            )
        )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=Path.home() / ".roplu-providers")
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("catalog")
    subs.add_parser("profiles", help="show packaged VM and service defaults offline")
    for command in ("show", "cleanup"):
        subs.add_parser(command).add_argument("run")
    for command in ("plan", "run"):
        p = subs.add_parser(command)
        p.add_argument("platform", choices=platforms.CATALOG)
        p.add_argument(
            "--config", type=Path, required=True, help="local JSON without credentials"
        )
        p.add_argument("--test", type=Path, required=True)
        p.add_argument("--key", default="first")
        p.add_argument("--timeout", type=int, default=180)
        p.add_argument("--assignment", type=Path)
        if command == "run":
            p.add_argument(
                "--approve",
                required=True,
                help="confirm sending this input and the provider charges in the reviewed plan",
            )
    a = parser.parse_args(argv)
    try:
        if a.action == "profiles":
            print(json.dumps(profiles.catalog(), indent=2))
            return 0
        if a.action == "catalog":
            print(json.dumps(catalog(), indent=2))
            return 0
        home = a.home.expanduser().absolute()
        if a.action in ("show", "cleanup"):
            if not NAME.fullmatch(a.run):
                raise ValueError("invalid run")
            ctx = (
                cleanup(home, a.run)
                if a.action == "cleanup"
                else Context.read(home / a.run)
            )
        else:
            config = load_object(a.config, 65536)
            assignment = load_object(a.assignment, 65536) if a.assignment else None
            plan, data = prepare(
                a.platform, config, a.test, a.timeout, a.key, assignment
            )
            if a.action == "plan":
                print(
                    json.dumps(
                        {
                            **plan,
                            "approve": digest(canonical(plan)),
                            "notice": "Review the input, provider account, cost and cleanup before run.",
                        },
                        indent=2,
                    )
                )
                return 0
            ctx = launch(home, plan, config, data, a.approve)
        print(json.dumps(ctx.receipt(), indent=2))
        return (
            0
            if ctx.phase == "closed"
            and (a.action == "cleanup" or ctx.result == "passed")
            else 1
        )
    except (Exception, KeyboardInterrupt) as exc:
        guidance = {
            "plan": "Check the workload, account, image, VM options, timeout and assignment in docs/providers.md. No job was launched.",
            "profiles": "Check the installed profile catalog against the reviewed release.",
            "cleanup": "Removal is unconfirmed. Retain the original home and verify provider identity before repeating cleanup.",
            "show": "Check the original private home, run ID and journal integrity.",
        }.get(
            a.action,
            "Check the plan and key. If a run ID was printed, inspect that run and use cleanup before any new dispatch.",
        )
        print(
            f"Provider operation stopped ({type(exc).__name__}). {guidance}",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":

    def stop(*_: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    raise SystemExit(main())
