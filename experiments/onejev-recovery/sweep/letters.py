"""Check the two equal-size pure four-bit formats with Roplu's own CLI call."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from protocol import CLI_FORMATS, MODELS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from measure import cases, digest, generation  # noqa: E402


def check_cli(model, fmt, directory):
    stem = model + "-" + fmt
    results = Path("sweep")
    ref = json.loads((results / (stem + ".json")).read_text())
    with TemporaryDirectory(dir=Path.cwd()) as work:
        path = (directory or Path(work)).resolve() / (stem + ".gguf")
        if directory is None:
            subprocess.run(
                [
                    "./llama-b8130/llama-quantize",
                    "--pure",
                    model + "-bf16.gguf",
                    path,
                    fmt.upper(),
                    "4",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
            )
        sha = digest(path)
        assert sha == ref["sha256"], (stem, sha)
        check = {"sha256": sha, "rows": []}
        for (case, obs, tools, goal), item in zip(cases(), ref["rows"], strict=True):
            assert (case, goal) == (item["id"], item["expected"])
            token, raw = generation(path, obs, tools, item["prompt_sha256"])
            print(stem, case, token, item["choice"], flush=True)
            check["rows"].append({"id": case, "generated": token, "stdout": raw})
        (results / (stem + "-cli.json")).write_text(json.dumps(check, indent=2) + "\n")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--gguf-dir", type=Path, help="Use existing files instead of rebuilding"
    )
    parser.add_argument("--models", nargs="+", choices=MODELS, default=MODELS)
    parser.add_argument(
        "--formats", nargs="+", choices=CLI_FORMATS, default=CLI_FORMATS
    )
    args = parser.parse_args()
    for fmt in args.formats:
        for model in args.models:
            check_cli(model, fmt, args.gguf_dir)
