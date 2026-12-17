"""Local, operator-driven maintenance. Never runs from an HTTP request."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys
from roplu.state.config import load_config
from roplu.state.db import Database
from roplu.state.maintenance import backup, restore, set_drain
from roplu.state.upgrade import activate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="roplu-admin")
    parser.add_argument(
        "--home", required=True, type=Path, help="dedicated local state path"
    )
    sub = parser.add_subparsers(required=True, dest="action")
    sub.add_parser("drain", help="stop new admissions")
    sub.add_parser("resume", help="allow new admissions")
    sub.add_parser("backup").add_argument("destination", type=Path)
    recover = sub.add_parser("restore", help="restore to a NEW home only")
    recover.add_argument("source", type=Path)
    recover.add_argument("digest")
    switch = sub.add_parser("activate", help="select a trusted pre-installed version")
    switch.add_argument("root", type=Path)
    switch.add_argument("version")
    args = parser.parse_args(argv)
    try:
        home = load_config(home=args.home).home
        report = {"action": args.action}
        if args.action == "restore":
            restore(args.source, args.digest, home)
        else:
            if not (home / "state.sqlite3").is_file():
                raise ValueError("initialize a Roplu home first")
            db = Database(home)
            if args.action == "backup":
                report["digest"] = backup(db, args.destination)
            elif args.action == "activate":
                activate(db, args.root, args.version)
            else:
                set_drain(db, args.action == "drain")
        print(json.dumps(report, sort_keys=True))
        return 0
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        print(
            f"Maintenance failed ({type(exc).__name__}). Check state, path, drain and version before retry.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
