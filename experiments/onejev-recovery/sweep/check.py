"""Verify all saved configurations offline. Optionally compare a local replay."""

import argparse
import csv
import io
import math
from pathlib import Path
import re
import sys

from protocol import CLI_FORMATS, FORMATS, MODELS, PURE

HERE = Path(__file__).resolve().parent
SAVED = HERE / "results"
sys.path.insert(0, str(HERE.parent))
from verify import FAMILIES, check_original, read  # noqa: E402


def validate_file(path, model, fmt, originals):
    run = read(path)
    stem = f"{model}-{fmt}"
    assert run["gguf"] == stem + ".gguf", stem
    assert re.fullmatch("[0-9a-f]{64}", run["sha256"]) and run["bytes"] > 0, stem
    kinds = run["tensor_types"]
    assert all(type(x) is int and x > 0 for x in kinds.values())
    assert kinds["f32"] == (121 if model == "qwen" else 133), stem
    assert sum(kinds.values()) == (290 if model == "qwen" else 320), stem
    if fmt in PURE or fmt == "bf16":
        assert set(kinds) == {"f32", fmt}, stem
    else:
        assert "bf16" not in kinds, stem
    rows = {}
    for r, orig in zip(run["rows"], originals, strict=True):
        case = orig["id"]
        assert all(r[k] == orig[k] for k in ("id", "expected", "prompt_sha256")), (
            stem,
            case,
        )
        assert r["ab_ids"] == [32, 33] and 0 < len(r["input_ids"]) < 256
        assert all(type(x) is int and x >= 0 for x in r["input_ids"])
        a, b = r["logits"]
        assert all(map(math.isfinite, (a, b))) and a != b
        assert r["choice"] == ("A" if a > b else "B"), (stem, case)
        assert math.isclose(
            r["p_a"], 1 / (1 + math.exp(b - a)), rel_tol=0, abs_tol=1e-12
        )
        rows[case] = r
    assert len(rows) == 12
    return run, rows


def validate(directory, originals):
    results = {}
    csv_file = io.StringIO()
    out = csv.writer(csv_file, lineterminator="\n")
    out.writerow(
        [
            "format",
            "checkpoint",
            "gguf_bytes",
            "correct",
            "restore_correct",
            "complete_pairs",
            "flips_vs_bf16",
            "picked_a",
            "weakest_case",
            "min_signed_margin",
            "misses",
        ]
    )
    long_file = io.StringIO()
    details = csv.writer(long_file, lineterminator="\n")
    details.writerow(
        [
            "format",
            "checkpoint",
            "case",
            "expected",
            "choice",
            "a_logit",
            "b_logit",
            "p_a_given_ab",
            "signed_margin",
            "changed_from_bf16",
        ]
    )
    print("Format    Qwen2.5    Qwen3.5    OneJev    (correct / complete pairs)")
    for fmt in FORMATS:
        scores = []
        for m in MODELS:
            stem = m + "-" + fmt
            data, rows = validate_file(directory / (stem + ".json"), m, fmt, originals)
            results[m, fmt] = (data, rows)
            baseline = results[m, "bf16"][1]
            errors = []
            flips = 0
            margins = {}
            for case, r in rows.items():
                assert baseline[case]["input_ids"] == r["input_ids"], (stem, case)
                if m == "tied":
                    assert (
                        r["input_ids"] == results["qwen35", fmt][1][case]["input_ids"]
                    ), case
                if r["choice"] != r["expected"]:
                    errors.append(case)
                changed = r["choice"] != baseline[case]["choice"]
                flips += changed
                x, y = r["logits"]
                margins[case] = (x - y) * (1 if r["expected"] == "A" else -1)
                details.writerow(
                    [
                        fmt,
                        m,
                        case,
                        r["expected"],
                        r["choice"],
                        x,
                        y,
                        r["p_a"],
                        round(margins[case], 8),
                        int(changed),
                    ]
                )
            if m == "tied":
                parent = results["qwen35", fmt][0]
                assert data["tensor_types"] == parent["tensor_types"], fmt
                assert parent["bytes"] - data["bytes"] == 7840, fmt
            pairs = sum(
                all(f"{family}_{k}" not in errors for k in "AB") for family in FAMILIES
            )
            restore = sum(
                f"{family}_{k}" not in errors for family in FAMILIES[:4] for k in "AB"
            )
            letter_a = sum(r["choice"] == "A" for r in rows.values())
            weakest = min(margins, key=margins.get)
            scores.append(f"{12 - len(errors):2d} / {pairs}")
            out.writerow(
                [
                    fmt,
                    m,
                    data["bytes"],
                    12 - len(errors),
                    restore,
                    pairs,
                    flips,
                    letter_a,
                    weakest,
                    round(margins[weakest], 8),
                    " ".join(errors),
                ]
            )
        print(f"{fmt:8}  " + "     ".join(scores))
    letters = 0
    for m in MODELS:
        for fmt in CLI_FORMATS:
            data, rows = results[m, fmt]
            assert data["bytes"] == results[m, "q4_0"][0]["bytes"], (m, fmt)
            cli = read(directory / f"{m}-{fmt}-cli.json")
            assert cli["sha256"] == data["sha256"], (m, fmt)
            for r, case in zip(cli["rows"], rows, strict=True):
                assert (
                    r["id"] == case
                    and r["stdout"].strip() == r["generated"] == rows[case]["choice"]
                ), (m, fmt, case)
                letters += 1
    print(f"All {letters} Q4_0 and IQ4_NL CLI letters agree with raw A/B logits.")
    return results, {
        "summary.csv": csv_file.getvalue(),
        "decisions.csv": long_file.getvalue(),
    }


def compare_originals(results):
    for m, old_name in [("qwen", "qwen"), ("tied", "onejev_text")]:
        for fmt in ("bf16", "q4_0", "q4_k_m"):
            run, rows = results[m, fmt]
            prior = read(HERE.parent / "results" / f"{old_name}-{fmt}.json")
            if m == "qwen":
                assert run["sha256"] == prior["sha256"]
            else:
                assert run["bytes"] < prior["bytes"]
            for r in prior["rows"]:
                row = rows[r["id"]]
                assert row["input_ids"] == r["input_ids"]
                assert row["choice"] == r["choice"], (m, fmt, r["id"])
                if m == "qwen" or fmt != "q4_k_m":
                    assert row["logits"] == r["logits"], (m, fmt, r["id"])
    print("Original Qwen controls and shared BF16 / Q4_0 OneJev logits match.")


def main():
    if not __debug__:
        raise SystemExit("Run without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rerun", nargs="?", type=Path)
    args = parser.parse_args()
    originals = check_original()
    print("\nSaved results")
    saved, tables = validate(SAVED, originals)
    compare_originals(saved)
    for filename, text in tables.items():
        assert (HERE / filename).read_text() == text, filename
    if args.rerun:
        if args.rerun.resolve() == SAVED.resolve():
            raise SystemExit("Use a fresh scratch directory")
        print("\nReplay")
        fresh, tables = validate(args.rerun, originals)
        for filename, text in tables.items():
            (args.rerun / filename).write_text(text)
        changed = 0
        for key, (data, rows) in fresh.items():
            reference, ref_rows = saved[key]
            if data["sha256"] != reference["sha256"]:
                print(key, "GGUF hash differs")
            assert data["tensor_types"] == reference["tensor_types"]
            for case, row in rows.items():
                assert row["input_ids"] == ref_rows[case]["input_ids"]
                if row["choice"] != ref_rows[case]["choice"]:
                    print(key, case, "decision differs")
                    changed += 1
        if changed:
            raise SystemExit(f"Changed decisions: {changed}. See decisions.csv.")
        count = sum(len(rows) for data, rows in fresh.values())
        print(f"All {count} decisions agree with the reference.")


if __name__ == "__main__":
    main()
