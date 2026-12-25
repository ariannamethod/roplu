"""Local command-line interface. Fleet reconciliation also probes the local Docker engine."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from roplu import __version__, platforms
from roplu.evidence import artifacts, records, verification
from roplu.execution import (
    attempts,
    doctor,
    recovery,
    restart,
    runner,
    selection,
    workload,
)
from roplu.integrations import bernstein
from roplu.integrations.exporters import JUnitExporter
from roplu.integrations.extensions import export_record
from roplu.state import documents
from roplu.workers import fleet, health, planning, peers, registry
from roplu.api import metrics, views
from roplu.state.config import Config, LimitsError, load_config, require_runnable
from roplu.state.db import Database
from roplu.execution.docker import Docker
from roplu.execution.preflight import EndpointError, PreflightError, PreflightTimeout
from roplu.api.server import make_server

_COLUMNS = {
    "nodes": ("id", "created_at"),
    "workers": ("id", "node_id", "effective_health", "draining", "heartbeat_at"),
    "resources": ("id", "worker_id", "state", "attempt_id"),
    "attempts": ("id", "resource_id", "task_id", "phase", "outcome", "reason"),
    "events": ("seq", "at", "attempt_id", "kind"),
    "pending": ("attempt_id", "resource_id", "phase", "action", "reason"),
}
_EXECUTION = {"demo", "run", "run-any", "cancel", "reconcile"}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="roplu", description="Manage local Node test slots."
    )
    parser.add_argument(
        "--home", type=Path, metavar="ABS", help="dedicated state directory"
    )
    parser.add_argument(
        "--config", type=Path, metavar="TOML", help="operator configuration"
    )
    parser.add_argument(
        "--json", action="store_true", help="write machine-readable output"
    )
    parser.add_argument("--version", action="version", version=f"roplu {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, description in (
        ("version", "show the installed version"),
        ("validate", "check the configuration without opening a database"),
        ("doctor", "diagnose the local Docker engine and pinned image without changes"),
        ("status", "summarize capacity and current work"),
        ("nodes", "list registered nodes"),
        ("workers", "list workers and effective health"),
        ("resources", "list slots and reservations"),
        ("attempts", "list recent and active attempts"),
        ("advice", "inspect eligible capacity without contacting Docker"),
        ("pending", "plan recovery without contacting Docker"),
        ("expire", "hold work on workers with stale heartbeats"),
        ("demo", "register a local slot and run the included test"),
    ):
        command = commands.add_parser(name, help=description)
        if name == "advice":
            command.add_argument(
                "--summary",
                action="store_true",
                help="count blocked slots by reason without displaying worker, slot or attempt IDs",
            )
    for name, description in (
        ("attempt", "show an execution record"),
        (
            "junit-report",
            "report an existing attempt as JUnit XML with its lifecycle status",
        ),
        ("artifact", "read a verified result"),
        ("withdraw", "release an unstarted attempt after verifying non-execution"),
        ("cancel", "request cancellation"),
        ("reconcile", "recheck an attempt without replaying it"),
    ):
        command = commands.add_parser(name, help=description)
        command.add_argument("id", metavar="ID")
        if name == "artifact":
            command.add_argument(
                "--output",
                type=Path,
                metavar="FILE",
                help="export exact bytes to a new private file",
            )
    verify = commands.add_parser(
        "verify-record", help="check saved evidence without local state or Docker"
    )
    verify.add_argument("record", type=Path, metavar="RECORD")
    verify.add_argument("--attempt-id", required=True, metavar="ID")
    verify.add_argument("--artifact", type=Path, metavar="FILE")
    for name, description in (
        ("heartbeat", "record a healthy worker observation"),
        ("drain", "stop admitting work on a worker"),
        ("resume", "clear the worker drain flag"),
        ("lost", "mark a worker lost and hold its work"),
    ):
        commands.add_parser(name, help=description).add_argument(
            "worker", metavar="WORKER"
        )
    envelope = commands.add_parser(
        "bernstein-report", help="export an offline report for a trusted task snapshot"
    )
    envelope.add_argument("id", metavar="ATTEMPT")
    envelope.add_argument("--task-file", type=Path, required=True)
    envelope.add_argument("--bernstein-version", required=True)
    group = commands.add_parser("fleet", help="review or apply local worker inventory")
    actions = group.add_subparsers(dest="action", required=True)
    for action in ("plan", "apply"):
        sub = actions.add_parser(action)
        sub.add_argument("manifest", type=Path)
        if action == "apply":
            sub.add_argument("--expect", required=True, metavar="PLAN_DIGEST")
    register = commands.add_parser("register", help="add a worker slot")
    for key in ("node", "worker", "resource"):
        register.add_argument(key, metavar=key.upper())
    run = commands.add_parser("run", help="run top-level .cjs tests on one slot")
    run.add_argument("resource", metavar="RESOURCE")
    run.add_argument("directory", type=Path, metavar="DIRECTORY")
    run.add_argument("--task", default="node-test")
    run_any = commands.add_parser(
        "run-any", help="run tests on the first eligible slot from an explicit list"
    )
    run_any.add_argument("directory", type=Path, metavar="DIRECTORY")
    run_any.add_argument(
        "--resource",
        dest="resources",
        action="append",
        required=True,
        metavar="RESOURCE",
        help="candidate local slot; repeat in preference order, up to 64 unique IDs",
    )
    run_any.add_argument("--task", required=True)
    events = commands.add_parser("events", help="list up to 100 lifecycle events")
    events.add_argument(
        "--after", type=int, default=0, help="exclusive sequence number"
    )
    serve = commands.add_parser(
        "serve", help="serve the read-only dashboard on localhost"
    )
    serve.add_argument(
        "--port", type=int, default=8765, help="default 8765, 0 for automatic"
    )
    platforms.parser(commands)
    peers.parser(commands)
    return parser


def _docker() -> Docker:
    try:
        return Docker()
    except EndpointError as exc:
        raise PreflightError(exc.code, "local Docker endpoint unavailable") from None


def _execute(args: argparse.Namespace, db: Database, cfg: Config) -> dict[str, Any]:
    if args.command in ("cancel", "reconcile"):
        current = attempts.fetch(db, args.id)
        if current["phase"] == "RELEASED":
            return current
        action = recovery.cancel if args.command == "cancel" else recovery.reconcile
        return action(db, _docker(), args.id)
    if args.command == "demo":
        return runner.submit(
            db,
            _docker(),
            cfg,
            "demo",
            "slot-1",
            workload.demo(),
            register_worker=("local", "worker-1"),
        )
    try:
        payload = workload.snapshot(args.directory)
    except OSError:
        raise ValueError("cannot read workload") from None
    if args.command == "run-any":
        return selection.submit_any(
            db, _docker(), cfg, args.task, args.resources, payload
        )
    return runner.submit(db, _docker(), cfg, args.task, args.resource, payload)


def _result(args: argparse.Namespace, db: Database, cfg: Config) -> Any:
    name = args.command
    if name == "withdraw":
        row = recovery.withdraw(db, args.id, _docker)
        if "non_execution" not in row["terminal"]:
            raise ValueError("attempt already executed")
        return row
    if name in _EXECUTION:
        return _execute(args, db, cfg)
    if name in ("status", "nodes", "workers", "resources", "attempts"):
        overview = views.overview(db, cfg.heartbeat_ttl_s)
        return overview if name == "status" else overview[name]
    if name in ("attempt", "junit-report"):
        return records.attempt_record(db, args.id)
    if name == "artifact":
        if args.output is not None:
            artifacts.export(db, args.id, args.output)
            return {"attempt_id": args.id, "exported": True}
        try:
            return json.loads(artifacts.read_bytes(db, args.id))
        except ValueError:
            raise RuntimeError("artifact verification failed") from None
    if name == "events":
        return metrics.events(db, after=args.after)
    if name == "advice":
        if args.summary:
            return planning.capacity_summary(db, cfg.heartbeat_ttl_s)
        return planning.advice(db, cfg.heartbeat_ttl_s)
    if name == "pending":
        return restart.plan(db)
    if name == "expire":
        return health.expire(db, cfg.heartbeat_ttl_s)
    if name == "lost":
        return recovery.mark_lost(db, args.worker)
    if name == "inventory":
        return platforms.command(db, args, cfg.heartbeat_ttl_s)
    if name == "peer":
        return peers.command(db, args, cfg.heartbeat_ttl_s)
    if name == "bernstein-report":
        task = documents.load_object(args.task_file, 1 << 20)
        return bernstein.report(
            task, records.attempt_record(db, args.id), version=args.bernstein_version
        )
    if name == "fleet":
        return fleet.reconcile(
            db,
            args.manifest,
            _docker(),
            cfg.heartbeat_ttl_s,
            expect=args.expect if args.action == "apply" else None,
        )
    if name == "register":
        registry.register(db, args.node, args.worker, args.resource)
        return {
            "node_id": args.node,
            "worker_id": args.worker,
            "resource_id": args.resource,
        }
    if name == "heartbeat":
        registry.heartbeat(db, args.worker)
        return {"worker_id": args.worker, "health": "OK"}
    if name in ("resume", "drain"):
        registry.drain(db, args.worker, name == "drain")
        return {"worker_id": args.worker, "draining": name == "drain"}
    raise ValueError("unknown command")


def _table(name: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        print(f"No {name}.")
        return
    columns = _COLUMNS[name]
    if name == "attempts":
        # The record keeps the cause of a hold. It is current only on HOLD.
        rows = [r if r["phase"] == "HOLD" else {**r, "reason": None} for r in rows]
    print("  ".join(key.upper() for key in columns))
    for row in rows:
        print(
            "  ".join(
                str(row[key]) if row.get(key) is not None else "-" for key in columns
            )
        )


def _show(args: argparse.Namespace, data: Any) -> None:
    name = args.command
    if name == "junit-report":
        sys.stdout.write(export_record(data, JUnitExporter()).decode("utf-8"))
    elif args.json:
        print(json.dumps(data, sort_keys=True, separators=(",", ":")))
    elif name == "doctor":
        print("Local Docker preflight", "ready" if data["ready"] else "not ready")
        for check in data["checks"]:
            print(f"[{check['status']}] {check['name']}: {check['message']}")
            if check["next_step"]:
                print(f"  Next: {check['next_step']}")
        if data["platform"] is not None:
            print("platform", data["platform"])
        print(
            "Admission and existing attempts are checked separately with advice and pending."
        )
    elif name == "status":
        print(f"Roplu {__version__}  {data['generated_at']}")
        print(
            "Slots  "
            + "  ".join(f"{key}={value}" for key, value in data["capacity"].items())
        )
        print("Eligible for admission", data["counts"]["eligible"])
        if data["drain"]:
            print("Global drain enabled")
        _table("workers", data["workers"])
        _table("attempts", data["attempts"])
    elif name in _COLUMNS:
        _table(name, data)
    elif name in _EXECUTION or name == "withdraw":
        _table("attempts", [data])
    elif name in ("expire", "lost"):
        print("Newly held attempts", ", ".join(data) or "none")
    elif name == "version":
        print(f"roplu {__version__}")
    elif name in (
        "attempt",
        "artifact",
        "fleet",
        "bernstein-report",
        "inventory",
        "peer",
    ):
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        for key, value in data.items():
            print(f"{key}  {value}")


def _serve(args: argparse.Namespace, db: Database, cfg: Config) -> None:
    with make_server(db, args.port, ttl_s=cfg.heartbeat_ttl_s) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(json.dumps({"url": url}) if args.json else url, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def _run(args: argparse.Namespace) -> int:
    if args.command == "junit-report" and args.json:
        raise ValueError("junit-report always writes XML")
    if args.command == "version":
        _show(args, {"version": __version__})
        return 0
    if args.command == "verify-record":
        _show(
            args, verification.verify_files(args.record, args.attempt_id, args.artifact)
        )
        return 0
    cfg = load_config(args.config, home=args.home)
    if args.command == "validate":
        require_runnable(cfg.limits())
        _show(args, {"valid": True})
        return 0
    if args.command == "doctor":
        report = doctor.inspect(Docker)
        _show(args, report)
        return 0 if report["ready"] else 3
    if args.command == "fleet" and not (cfg.home / "state.sqlite3").is_file():
        raise fleet.FleetConflict("Initialize this home with roplu status first.")
    try:
        existing_only = (
            args.command
            in (
                "fleet",
                "bernstein-report",
                "junit-report",
            )
            or (args.command == "advice" and args.summary)
            or (args.command == "artifact" and args.output is not None)
        )
        db = Database(cfg.home, initialize=not existing_only)
    except ValueError:
        raise RuntimeError("unsupported database") from None
    if args.command == "serve":
        _serve(args, db, cfg)
        return 0
    result = _result(args, db, cfg)
    _show(args, result)
    if args.command == "junit-report":
        result = result["attempt"]
    if (
        args.command == "inventory"
        and args.action == "refresh"
        and result.get("reason")
    ):
        return 3
    if (
        args.command in _EXECUTION
        or args.command == "junit-report"
        or (args.command == "peer" and args.action in ("run", "recover"))
    ):
        if result["phase"] != "RELEASED":
            return 3
        if result["outcome"] != "SUCCEEDED":
            return 1 if result["outcome"] in ("FAILED", "CANCELLED", "TIMEOUT") else 3
    return 0


def main(argv: list[str] | None = None) -> int:
    """Return a process status without exposing exceptions or local paths."""
    args = _parser().parse_args(argv)
    code = 3
    try:
        return _run(args)
    except (fleet.FleetConflict, peers.PeerError, LimitsError) as exc:
        code, message = 2, str(exc)
    except KeyError:
        code, message = 2, "Requested identifier or artifact not found."
    except selection.NoEligibleResource:
        code, message = (
            2,
            "No eligible candidate slot. Inspect advice and pending attempts.",
        )
    except ValueError:
        code, message = 2, "Invalid configuration, input or admission request."
        if args.command == "verify-record":
            message = "Evidence does not match. Check the saved attempt ID, record and exact artifact bytes."
        if args.command == "junit-report":
            message = "Use junit-report without --json and check the execution record and artifact."
        if args.command == "bernstein-report":
            message = (
                "Check the Bernstein version, in-progress task and execution record."
            )
        if args.command == "fleet":
            message = "Invalid local fleet manifest. Check schema, worker IDs and slot limits."
        if args.command == "withdraw":
            message = (
                "Cannot withdraw. Check for prior execution or incomplete evidence."
            )
    except (PreflightError, PreflightTimeout) as exc:
        message = doctor.explain(exc.code)
        if args.command == "withdraw":
            message = f"Withdrawal unconfirmed. {message}"
    except (OSError, RuntimeError, sqlite3.Error):
        message = "Operation failed. Check the local state directory and service availability."
        if args.command == "doctor":
            message = "Check the local Docker engine and the cached worker image."
        elif args.command in _EXECUTION or args.command == "fleet":
            message = "Check the local Docker engine, the cached worker image and pending attempts. Run doctor for details."
        elif args.command == "withdraw":
            message = "Withdrawal unconfirmed. Inspect the attempt and pending plan before retrying."
        elif args.command == "artifact":
            message = "Artifact verification or export failed. Check the stored bytes and use a new output filename."
        elif args.command == "verify-record":
            message = "Cannot read evidence. Supply readable regular files."
    except KeyboardInterrupt:
        message = "Interrupted. Inspect pending attempts before retrying."
    print(json.dumps({"error": message}) if args.json else message, file=sys.stderr)
    return code
