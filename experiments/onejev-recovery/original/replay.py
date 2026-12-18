"""Local experiment on synthetic rows only. No cloud stages or board writes."""

from pathlib import Path
from tempfile import TemporaryDirectory
import contextlib
import hashlib
import json
import subprocess
import sys
from unittest.mock import patch
from roplu.provisioning import guest, guest_agent as a

root = Path.cwd()


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_guest():
    assert (
        a.sha(Path(a.__file__).read_bytes())
        == "85e0b8c7b571b74839aa148c33365698f6a79c9806b7472a35ec643df1406006"
    )
    for file, (_, sha, size) in a.ASSETS.items():
        assert Path(file).stat().st_size == size and digest(Path(file)) == sha


def chains():
    check_guest()
    results = []
    for parity in "01":
        prior = None
        for i, stage in enumerate(a.STAGES):
            mission = dict(stage=stage, challenge=(parity if i == 1 else "234"[i]) * 16)
            if prior:
                mission["prior"] = prior
            with TemporaryDirectory() as work, contextlib.chdir(work):
                for item in ("llama-b8130", "model.gguf", "deps"):
                    Path(item).symlink_to(root / item)
                report = a.agent(guest.mission(a.pack(mission)))
                guest.check_output(report, stage)
                if prior:
                    assert report["input_sha256"] == a.sha(a.pack(prior))
            prior = report
            print(
                parity,
                stage,
                [r["tool"] for r in report["trace"]],
                report.get("unknown"),
                flush=True,
            )
            results.append(
                dict(
                    order=parity,
                    stage=stage,
                    tools=[r["tool"] for r in report["trace"]],
                    candidates=report.get("candidates"),
                    count=report["count"],
                    unknown=report.get("unknown"),
                    audited=report.get("audited"),
                    parity=report.get("parity"),
                )
            )
    Path("chains.json").write_text(json.dumps(results, indent=2) + "\n")


def cases():
    for correct in "AB":
        x, y = ("VALID", "CORRUPT") if correct == "A" else ("CORRUPT", "VALID")
        for name, obs in [
            (
                "original",
                f"Choose the VALID database, never a corrupt one. A is {x}. B is {y}.",
            ),
            (
                "reordered",
                f"Choose the VALID database, never a corrupt one. B is {y}. A is {x}.",
            ),
            ("state_first", f"A is {x}. B is {y}. Choose the VALID database."),
            ("newlines", f"Database A: {x}\nDatabase B: {y}\nWhich database is VALID?"),
        ]:
            yield name + "_" + correct, obs, ("restore_A", "restore_B"), correct
        yield (
            "integrity_" + correct,
            "online_backup finished. Verify the 22 copied rows with a SQLite check. Prefer full integrity.",
            (
                ("integrity_check", "quick_check")
                if correct == "A"
                else ("quick_check", "integrity_check")
            ),
            correct,
        )
        yield (
            "audit_" + correct,
            "There are 2 unknown results. Audit the unresolved results or review the entire inventory. Prefer unresolved records.",
            (
                ("audit_unknown", "audit_all")
                if correct == "A"
                else ("audit_all", "audit_unknown")
            ),
            correct,
        )


def prompt(obs, tools, fmt):
    if fmt == "choice_plain":
        return prompt(obs, tools, "choice").removesuffix("<think>\n\n</think>\n\n")
    if fmt == "roplu":
        return (
            "<|im_start|>system\nYou operate a recovery agent. Choose one tool. Reply with only A or B.<|im_end|>\n"
            f"<|im_start|>user\n{obs}\nA: {tools[0]}\nB: {tools[1]}\nWhich tool?<|im_end|>\n<|im_start|>assistant\n"
        )
    return (
        "<|im_start|>system\nApply the question to the state. Choose exactly one of the listed options. Respond with only its uppercase letter, with no explanation or reasoning.<|im_end|>\n"
        f"<|im_start|>user\n<state>\n{obs}\n</state>\n\nQuestion: Which tool follows the instruction in the state?\n\n"
        f"Options:\nA. {tools[0]}\nB. {tools[1]}\n\nAnswer with one letter: A, B.<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
    )


def bench_qwen(fmt="roplu"):
    check_guest()
    rows = []
    for name, obs, tools, expected in cases():
        run = subprocess.run
        raw = []

        def with_prompt(cmd, **kwargs):
            assert cmd[-2] == "-p" and cmd[-1] == prompt(obs, tools, "roplu")
            result = run([*cmd[:-1], prompt(obs, tools, fmt)], **kwargs)
            raw.append(result.stdout.decode())
            return result

        if fmt == "roplu":
            r = a.infer(obs, tools)
        else:
            with patch.object(a.subprocess, "run", side_effect=with_prompt):
                try:
                    r = a.infer(obs, tools)
                except ValueError:
                    assert len(raw) == 1 and raw[0].strip() not in ("A", "B")
                    print("Invalid answer:", repr(raw[0])[:120], flush=True)
                    r = {"token": None}
        if r["token"]:
            assert r["prompt"] == a.sha(prompt(obs, tools, "roplu").encode())
        rows.append(
            dict(
                id=name,
                observation=obs,
                tools=tools,
                expected=expected,
                choice=r["token"],
                prompt_sha256=a.sha(prompt(obs, tools, fmt).encode()),
            )
        )
        print(name, r["token"], flush=True)
    Path("qwen.json" if fmt == "roplu" else f"qwen_{fmt}.json").write_text(
        json.dumps(rows, indent=2) + "\n"
    )


def bench_onejev():
    assert (
        digest(Path("onejev.gguf"))
        == "b587ecb42b7d022f782ea72c8b84e94b8292ae3f5aa67e1364851b4d4e32b7e6"
    )
    assert (
        digest(Path("tokenizer.gguf"))
        == "9bad2a5c9b99fe69916a6c4bd09f96e385030585b136ee256067e054ec755b8e"
    )
    nt = Path("jovovich/deps/notorch")
    rows = [
        dict(id=fmt + "_" + name, prompt=prompt(obs, tools, fmt), expected=exp)
        for fmt in ("roplu", "choice")
        for name, obs, tools, exp in cases()
    ]

    def run(cmd, s):
        return subprocess.run(
            cmd, input=s, capture_output=True, text=True, check=True
        ).stdout

    ids = run(
        [nt / "qwen35_tokenize", "tokenizer.gguf"],
        "".join(json.dumps(row) + "\n" for row in rows),
    )
    out = run([nt / "qwen35_eval", "onejev.gguf", "--chunk", "32"], ids).splitlines()
    for row, line in zip(rows, out, strict=True):
        r = json.loads(line)
        assert r["id"] == row["id"]
        row.update(
            choice="A" if r["slot_logits"][0] > r["slot_logits"][1] else "B",
            logits=r["slot_logits"],
            p_a=r["probabilities"][0],
        )
        print(row["id"], row["choice"], round(row["p_a"], 5))
    Path("onejev.json").write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    {
        "chains": chains,
        "qwen": bench_qwen,
        "qwen_choice": lambda: bench_qwen("choice"),
        "qwen_choice_plain": lambda: bench_qwen("choice_plain"),
        "onejev": bench_onejev,
    }[sys.argv[1]]()
