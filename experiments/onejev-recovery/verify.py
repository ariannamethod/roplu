"""Offline validation of both studies, plus a row-by-row comparison of a rerun."""

import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ORIGINAL = HERE / "original"
SAVED = HERE / "results"
sys.path.insert(0, str(HERE.parents[1] / "src"))
from original.replay import cases, prompt  # noqa: E402

MODELS = ("qwen", "onejev_text")
MODES = ("q4_0", "q4_k_m", "bf16")
FAMILIES = ("original", "reordered", "state_first", "newlines", "integrity", "audit")


def read(path):
    return json.loads(path.read_text())


def check_original():
    # Rebuild in isolation so that disagreement cannot overwrite saved evidence.
    with TemporaryDirectory() as work:
        for path in ORIGINAL.glob("*.json"):
            shutil.copyfile(path, Path(work) / path.name)
        subprocess.run(
            [sys.executable, "-B", ORIGINAL / "summarize.py"], cwd=work, check=True
        )
        assert (Path(work) / "pairs.csv").read_bytes() == (
            ORIGINAL / "pairs.csv"
        ).read_bytes()
    rows = read(ORIGINAL / "qwen.json")
    for row, (name, obs, tools, goal) in zip(rows, cases(), strict=True):
        assert (row["id"], row["observation"], row["tools"], row["expected"]) == (
            name,
            obs,
            list(tools),
            goal,
        )
        expected = hashlib.sha256(prompt(obs, tools, "roplu").encode()).hexdigest()
        assert row["prompt_sha256"] == expected
    assert {r["id"] for r in rows} == {f"{f}_{k}" for f in FAMILIES for k in "AB"}
    chains = read(ORIGINAL / "chains.json")
    for restore, target in [(chains[1], "B"), (chains[4], "A")]:
        assert restore["candidates"]["AB".index(target)] == "VALID"
        assert restore["tools"][0] == "restore_A"
        assert ("recover_backup" in restore["tools"]) == (target == "B")
    return rows


def check(directory, originals):
    models, tokens = {}, {}
    for mode in MODES:
        for model in MODELS:
            stem = f"{model}-{mode}"
            run = read(directory / (stem + ".json"))
            assert run["gguf"] == stem + ".gguf"
            assert re.fullmatch("[a-f0-9]{64}", run["sha256"]) and run["bytes"] > 0
            types = run["tensor_types"]
            assert all(type(n) is int and n > 0 for n in types.values())
            assert sum(types.values()) == (290 if model == "qwen" else 321)
            if mode == "q4_0":
                assert types == (
                    {"f32": 121, "q4_0": 169}
                    if model == "qwen"
                    else {"f32": 133, "q4_0": 188}
                )
            elif mode == "bf16":
                assert set(types) == {"f32", "bf16"}
            else:
                assert {"q4_K", "q6_K"} <= set(types)
            by_id = {}
            for row, baseline in zip(run["rows"], originals, strict=True):
                for key in ("id", "expected", "prompt_sha256"):
                    assert row[key] == baseline[key], (stem, key)
                case = row["id"]
                ids = row["input_ids"]
                assert 0 < len(ids) < 256 and all(
                    type(i) is int and i >= 0 for i in ids
                )
                assert tokens.setdefault((model, case), ids) == ids
                assert row["ab_ids"] == [32, 33]
                x, y = row["logits"]
                assert math.isfinite(x) and math.isfinite(y) and x != y
                assert ("A" if x > y else "B") == row["choice"], (stem, case)
                assert math.isclose(
                    1 / (1 + math.exp(y - x)), row["p_a"], abs_tol=1e-12, rel_tol=0
                )
                if mode != "bf16":
                    output = row["stdout"].strip()
                    assert row["generated"] == (
                        output if output in ("A", "B") else None
                    )
                    if directory == SAVED:
                        assert row["choice"] == row["generated"], (stem, case)
                else:
                    assert "generated" not in row and "stdout" not in row
                by_id[case] = row
            models[mode, model] = by_id
            for col in ["choice"] if mode == "bf16" else ["choice", "generated"]:
                pairs = [[by_id[f"{f}_{k}"][col] == k for k in "AB"] for f in FAMILIES]
                print(
                    f"{stem:22} {col:10} {sum(map(sum, pairs)):2}/12, {sum(map(all, pairs))}/6 complete pairs"
                )
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(
        [
            "format",
            "case",
            "target",
            "qwen_ab",
            "onejev_ab",
            "qwen_generated",
            "onejev_generated",
            "qwen_p_a",
            "onejev_p_a",
            "prompt_sha256",
        ]
    )
    for mode in MODES:
        for family in FAMILIES:
            for k in "AB":
                q, j = [models[mode, m][family + "_" + k] for m in MODELS]
                writer.writerow(
                    [
                        mode,
                        family,
                        k,
                        q["choice"],
                        j["choice"],
                        q.get("generated", "-"),
                        j.get("generated", "-"),
                        q["p_a"],
                        j["p_a"],
                        q["prompt_sha256"],
                    ]
                )
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rerun", type=Path, nargs="?")
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Run without -O")
    originals = check_original()
    print("\nSaved matched runs")
    report = check(SAVED, originals)
    assert (HERE / "pairs.csv").read_text() == report, "Saved CSV differs from logits"
    if args.rerun:
        if args.rerun.resolve() == SAVED.resolve():
            raise SystemExit("Choose a separate results directory")
        print("\nFresh matched runs")
        rerun = check(args.rerun, originals)
        (args.rerun / "pairs.csv").write_text(rerun)
        different = 0
        for key in (f"{model}-{mode}" for mode in MODES for model in MODELS):
            ref, fresh = [read(path / (key + ".json")) for path in (SAVED, args.rerun)]
            if ref["sha256"] != fresh["sha256"]:
                print(key, "GGUF SHA-256 differs")
            for a, b in zip(ref["rows"], fresh["rows"], strict=True):
                assert a["input_ids"] == b["input_ids"]
                if (a["choice"], a.get("generated")) != (
                    b["choice"],
                    b.get("generated"),
                ):
                    print(key, a["id"], "decision differs")
                    different += 1
        if different:
            raise SystemExit(
                f"{different} changed decisions. See the regenerated pairs.csv"
            )
        print("All 72 binary decisions and 48 generated answers match the saved run.")


if __name__ == "__main__":
    main()
