"""Run the fixed Roplu decision pairs. All writes stay in the scratch directory."""

import contextlib
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tokenizers import Tokenizer
from original.replay import a, cases, digest, prompt

HERE = Path(__file__).resolve().parent
WORK = Path.cwd()


def generation(model, obs, tools, expected_hash):
    """Call the original one-token guest function with just the GGUF swapped."""
    raw = []
    run = subprocess.run

    def capture(cmd, **kwargs):
        assert cmd[-2] == "-p" and a.sha(cmd[-1].encode()) == expected_hash
        result = run(cmd, **kwargs)
        raw.append(result.stdout.decode())
        return result

    with TemporaryDirectory() as work, contextlib.chdir(work):
        for folder in ("llama-b8130", "deps"):
            Path(folder).symlink_to(WORK / folder)
        Path("model.gguf").symlink_to(model)
        with patch.object(a.subprocess, "run", side_effect=capture):
            try:
                decision = a.infer(obs, tools)
            except ValueError:
                if len(raw) != 1 or raw[0].strip() in ("A", "B"):
                    raise
                return None, raw[0]
    assert decision["prompt"] == expected_hash
    assert raw[0].strip() == decision["token"]
    return decision["token"], raw[0]


def pretty(data):
    """Keep the token sequence on one line per row for GitHub diffs."""
    text = json.dumps(data, indent=2, allow_nan=False)
    return (
        re.sub(r"\[\s*[0-9., eE+\-\n]+\]", lambda m: json.dumps(json.loads(m[0])), text)
        + "\n"
    )


def measure(stem, *, cli=None, directory=Path("results")):
    model = WORK / (stem + ".gguf")
    key, mode = stem.split("-")
    source = {
        "onejev_text": "onejev",
        "tied": "onejev",
        "qwen": "qwen",
        "qwen35": "qwen35",
    }[key]
    if cli is None:
        cli = mode != "bf16"
    tokenizer = Tokenizer.from_file(source + "/tokenizer.json")
    labels = [tokenizer.encode(k, add_special_tokens=False).ids for k in "AB"]
    rows = list(cases())
    texts = [prompt(obs, tools, "roplu") for _, obs, tools, _ in rows]
    saved = json.loads((HERE / "original/qwen.json").read_text())
    assert [r[0] for r in rows] == [r["id"] for r in saved]
    hashes = [hashlib.sha256(s.encode()).hexdigest() for s in texts]
    assert hashes == [r["prompt_sha256"] for r in saved]
    proc = subprocess.run(
        ["./score", model],
        input="".join(s + "\0" for s in texts),
        text=True,
        capture_output=True,
    )
    if proc.returncode:
        raise RuntimeError(proc.stderr[-1500:])
    types = {
        t: int(n)
        for t, n in re.findall(r"- type\s+(\w+):\s+(\d+) tensors", proc.stderr)
    }
    assert types
    if mode == "q4_0":
        assert set(types) == {"q4_0", "f32"}
    data = dict(
        gguf=model.name,
        sha256=digest(model),
        bytes=model.stat().st_size,
        tensor_types=types,
        rows=[],
    )
    print(stem, types, flush=True)
    for row, text, sha, line in zip(
        rows, texts, hashes, proc.stdout.splitlines(), strict=True
    ):
        name, obs, tools, target = row
        x, y, ta, tb, *tokens = line.split()
        ids = list(map(int, tokens))
        assert labels == [[int(ta)], [int(tb)]]
        assert ids == tokenizer.encode(text, add_special_tokens=False).ids, name
        x, y = float(x), float(y)
        assert math.isfinite(x) and math.isfinite(y) and x != y
        choice = "A" if x > y else "B"
        item = dict(
            id=name,
            expected=target,
            prompt_sha256=sha,
            input_ids=ids,
            ab_ids=[int(ta), int(tb)],
            logits=[x, y],
            choice=choice,
            p_a=1 / (1 + math.exp(y - x)),
        )
        if cli:
            item["generated"], item["stdout"] = generation(model, obs, tools, sha)
        data["rows"].append(item)
        print(name, choice, item.get("generated", "-"), flush=True)
    dest = directory / (stem + ".json")
    dest.parent.mkdir(exist_ok=True)
    dest.write_text(pretty(data))
    return data


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O")
    assert (
        a.sha(Path(a.__file__).read_bytes())
        == "85e0b8c7b571b74839aa148c33365698f6a79c9806b7472a35ec643df1406006"
    )
    for stem in sys.argv[1:] or [
        m + "-" + q for q in ("q4_0", "q4_k_m", "bf16") for m in ("qwen", "onejev_text")
    ]:
        measure(stem)
