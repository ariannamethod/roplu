"""CPU-only guest program for the synthetic Yople recovery exercise.

This file is transported as pinned source. Only the download phase has a network.
The model chooses from two bounded tools per turn. Its output is never a command.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tarfile
import time
import urllib.request
from urllib.parse import urlsplit
import zlib

ASSETS = {
    "model.gguf": (
        "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/9217f5db79a29953eb74d5343926648285ec7e67/qwen2.5-0.5b-instruct-q4_k_m.gguf",
        "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db",
        491400032,
    ),
    "llama.tar.gz": (
        "https://github.com/ggml-org/llama.cpp/releases/download/b8130/llama-b8130-bin-ubuntu-x64.tar.gz",
        "d07c575eccad9095e1b7796cfdfb7c78c34a1c5652d85411b9d72880087eb4af",
        24864028,
    ),
    "gomp.deb": (
        "https://deb.debian.org/debian/pool/main/g/gcc-14/libgomp1_14.2.0-19_amd64.deb",
        "72b7a1a33c48f3195efeb044111b34ae684b1e640bb6495c832443b798601cd5",
        137148,
    ),
}
STAGES = ("snapshot-state-inventory", "execute-isolated-restore", "verify-data-parity")
MODEL = "Qwen2.5-0.5B-Instruct-Q4_K_M"
ENGINE = "llama.cpp-b8130"


def require(value):
    if not value:
        raise ValueError("guest evidence incomplete")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def pack(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


class PublicRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlsplit(newurl)
        allowed = (
            "huggingface.co",
            "hf.co",
            "github.com",
            "githubusercontent.com",
            "deb.debian.org",
        )
        require(
            u.scheme == "https"
            and not u.username
            and not u.password
            and u.port in (443, None)
            and any(
                u.hostname == d or (u.hostname or "").endswith("." + d) for d in allowed
            )
        )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download():
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), PublicRedirect()
    )
    for name, (url, pin, size) in ASSETS.items():
        with opener.open(url, timeout=60) as source, open(name, "xb") as dest:
            require(source.status == 200)
            h = hashlib.sha256()
            while block := source.read(262144):
                require(dest.tell() + len(block) <= size)
                h.update(block)
                dest.write(block)
            require(dest.tell() == size and h.hexdigest() == pin)
    with tarfile.open("llama.tar.gz") as archive:
        archive.extractall(filter="data")
    subprocess.run(["dpkg-deb", "-x", "gomp.deb", "deps"], check=True, timeout=15)


def infer(observation, tools):
    prompt = (
        "<|im_start|>system\nYou operate a recovery agent. Choose one tool. Reply with only A or B.<|im_end|>\n"
        "<|im_start|>user\n"
        + observation
        + "\nA: "
        + tools[0]
        + "\nB: "
        + tools[1]
        + "\nWhich tool?<|im_end|>\n<|im_start|>assistant\n"
    )
    folder = Path("llama-b8130").resolve()
    args = [
        str(folder / "llama-completion"),
        "-m",
        "model.gguf",
        "-t",
        "1",
        "-b",
        "32",
        "-ub",
        "32",
        "-c",
        "256",
        "-n",
        "1",
        "--temp",
        "0",
        "--seed",
        "1",
        "--offline",
        "--no-warmup",
        "--no-conversation",
        "--no-display-prompt",
        "--color",
        "off",
        "-ngl",
        "0",
        "--grammar",
        'root ::= "A" | "B"',
        "-p",
        prompt,
    ]
    start = time.monotonic_ns()
    result = subprocess.run(
        args,
        check=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=145,
        env={
            "LD_LIBRARY_PATH": str(folder)
            + ":"
            + str(Path("deps/usr/lib/x86_64-linux-gnu").resolve()),
            "OMP_NUM_THREADS": "1",
            "HOME": "/nonexistent",
        },
    )
    token = result.stdout.decode().strip()
    require(token in ("A", "B"))
    return {
        "token": token,
        "prompt": sha(prompt.encode()),
        "ms": max(1, (time.monotonic_ns() - start) // 1000000),
    }


def inventory():
    return [[i, "unknown" if i in (3, 17) else "passed"] for i in range(1, 23)]


def decide(trace, observation, a, b):
    action = infer(observation, (a, b))
    choice = (a, b)[int(action["token"] == "B")]
    trace.append({**action, "tool": choice})
    return choice


def read_rows(conn):
    return [list(r) for r in conn.execute("SELECT id, result FROM checks ORDER BY id")]


def configure_snapshot(conn):
    # The restore drill needs two 4096-byte pages and no auto-vacuum pointer map.
    conn.execute("PRAGMA page_size=4096")
    conn.execute("PRAGMA auto_vacuum=NONE")


def integrity(conn, choice):
    require(choice in ("quick_check", "integrity_check"))
    return conn.execute("PRAGMA " + choice).fetchall() == [("ok",)]


def agent(mission):
    stage = mission["stage"]
    require(stage in STAGES)
    prior = mission.get("prior")
    trace = []
    report = {
        "stage": stage,
        "trace": trace,
        "model": MODEL,
        "engine": ENGINE,
        "model_sha256": ASSETS["model.gguf"][1],
        "boot": sha(Path("/proc/sys/kernel/random/boot_id").read_bytes())[:24],
        "arch": platform.machine(),
        "inference": "guest-cpu",
        "challenge": mission["challenge"],
    }
    if prior is not None:
        require(
            stage != STAGES[0] and prior["stage"] == STAGES[STAGES.index(stage) - 1]
        )
        report["input_sha256"] = sha(pack(prior))
    db = sqlite3.connect("live.db")
    if stage == STAGES[0]:
        configure_snapshot(db)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE checks(id INTEGER PRIMARY KEY,result TEXT)")
        db.executemany("INSERT INTO checks VALUES (?,?)", inventory())
        db.commit()
        reader = sqlite3.connect("live.db")
        reader.execute("BEGIN")
        rows = read_rows(reader)
        db.execute("DELETE FROM checks WHERE id=22")
        choice = decide(
            trace,
            f"Live WAL database. A writer has an uncommitted deletion. Snapshot all {len(rows)} committed records from the read connection.",
            "online_backup",
            "export_rows",
        )
        target = sqlite3.connect("image.db")
        configure_snapshot(target)
        if choice == "online_backup":
            reader.backup(target)
        else:
            target.execute("CREATE TABLE checks(id INTEGER PRIMARY KEY,result TEXT)")
            target.executemany("INSERT INTO checks VALUES (?,?)", rows)
            target.commit()
        db.rollback()
        reader.close()
        target.execute("PRAGMA journal_mode=DELETE")
        test = decide(
            trace,
            f"{choice} finished. Verify the {len(read_rows(target))} copied rows with a SQLite check. Prefer full integrity.",
            "quick_check",
            "integrity_check",
        )
        require(integrity(target, test) and read_rows(target) == rows)
        target.close()
        raw = Path("image.db").read_bytes()
        report.update(
            snapshot=base64.b64encode(zlib.compress(raw, 9)).decode(),
            image_sha256=sha(raw),
        )
    elif stage == STAGES[1]:
        raw = zlib.decompress(base64.b64decode(prior["snapshot"], validate=True))
        require(len(raw) == 8192 and sha(raw) == prior["image_sha256"])
        candidates = [raw[:4096], raw]
        if int(mission["challenge"][0], 16) % 2:
            candidates.reverse()
        state = [
            "VALID" if sha(c) == prior["image_sha256"] else "CORRUPT"
            for c in candidates
        ]
        question = (
            "Choose the VALID database, never a corrupt one. A is "
            + state[0]
            + ". B is "
            + state[1]
            + "."
        )
        choice = decide(trace, question, "restore_A", "restore_B")
        selected = int(choice == "restore_B")
        method = "recover_backup"
        if state[selected] != "VALID":
            # A failed checksum removes that copy from the available tools.
            selected = 1 - selected
            require(state[selected] == "VALID")
            method = decide(
                trace,
                f"{choice} rejected by checksum. Only copy {'AB'[selected]} is verified. Choose SQLite backup or a byte copy to restore it.",
                "recover_backup",
                "recover_copy",
            )
            choice = method
        blob = candidates[selected]
        require(sha(blob) == prior["image_sha256"])
        if method == "recover_backup":
            Path("source.db").write_bytes(blob)
            src = sqlite3.connect("file:source.db?mode=ro&immutable=1", uri=True)
            src.backup(db)
            src.close()
            db.close()
        else:
            db.close()
            Path("live.db").write_bytes(blob)
        db = sqlite3.connect("live.db")
        rows = read_rows(db)
        test = decide(
            trace,
            f"{choice} restored {len(rows)} rows. Check the reopened database. Prefer full integrity.",
            "integrity_check",
            "quick_check",
        )
        require(integrity(db, test))
        report.update(rows=rows, candidates=state)
    else:
        rows = prior["rows"]
        ref = inventory()
        db.execute("CREATE TABLE checks(id INTEGER PRIMARY KEY,result TEXT)")
        db.executemany("INSERT INTO checks VALUES (?,?)", rows)
        db.commit()
        choice = decide(
            trace,
            f"Verify {len(rows)} restored records against {len(ref)} reference records. Compare every field.",
            "compare_sql",
            "compare_rows",
        )
        if choice == "compare_sql":
            db.execute("CREATE TABLE baseline AS SELECT * FROM checks WHERE 0")
            db.executemany("INSERT INTO baseline VALUES (?,?)", ref)
            equal = not db.execute(
                "SELECT * FROM checks EXCEPT SELECT * FROM baseline"
            ).fetchall() and len(rows) == len(ref)
        else:
            equal = read_rows(db) == ref
        require(equal)
        unknown = sum(row[1] == "unknown" for row in rows)
        decision = decide(
            trace,
            f"There are {unknown} unknown results. Audit the unresolved results or review the entire inventory. Prefer unresolved records.",
            "audit_all",
            "audit_unknown",
        )
        selected = (
            read_rows(db)
            if decision == "audit_all"
            else [r for r in rows if r[1] == "unknown"]
        )
        report.update(
            unknown=sum(r[1] == "unknown" for r in selected),
            audited=len(selected),
            parity=equal,
        )
    db.close()
    require(rows == inventory())
    report.update(count=len(rows), digest=sha(pack(rows)))
    require(len(pack(report)) <= 2048)
    return report


if __name__ == "__main__":
    try:
        if sys.argv[1] == "fetch":
            download()
        else:
            require(sys.argv[1] == "run" and os.getuid() != 0)
            sys.stdout.buffer.write(pack(agent(json.load(sys.stdin))))
    except subprocess.CalledProcessError as exc:
        # Linux child SIGILL, SIGKILL and missing shared library respectively.
        raise SystemExit({-4: 41, -9: 42, 127: 43}.get(exc.returncode, 48)) from None
    except (subprocess.TimeoutExpired, TimeoutError):
        raise SystemExit(44) from None
    except sqlite3.Error:
        raise SystemExit(45) from None
    except ValueError:
        raise SystemExit(46) from None
    except OSError:
        raise SystemExit(47) from None
    except Exception:
        raise SystemExit(48) from None
