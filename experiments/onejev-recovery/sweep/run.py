"""Measure all formats from the same BF16 sources, one GGUF at a time."""

from pathlib import Path
import argparse
import subprocess
import sys

from protocol import FORMATS, MODELS, PURE

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from measure import measure, a  # noqa: E402


def run(model, mode):
    stem = model + "-" + mode
    source = Path(model + "-bf16.gguf")
    path = Path(stem + ".gguf")
    if not source.is_file():
        raise FileNotFoundError(source)
    print("Starting", stem, flush=True)
    if mode != "bf16":
        if path.exists() or path.is_symlink():
            raise FileExistsError(path)
        args = ["--pure"] if mode in PURE else []
        quant = subprocess.run(
            ["./llama-b8130/llama-quantize", *args, source, path, mode.upper(), "4"],
            capture_output=True,
            text=True,
        )
        if quant.returncode:
            raise RuntimeError(
                f"quantizer exit {quant.returncode} for {stem}\n{quant.stderr[-1600:]}"
            )
    data = measure(stem, cli=False, directory=Path("sweep"))
    print(
        "Completed",
        stem,
        sum(r["choice"] == r["expected"] for r in data["rows"]),
        data["bytes"],
        flush=True,
    )
    if mode != "bf16":
        path.unlink()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O")
    assert (
        a.sha(Path(a.__file__).read_bytes())
        == "85e0b8c7b571b74839aa148c33365698f6a79c9806b7472a35ec643df1406006"
    )
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="+", choices=MODELS, default=MODELS)
    parser.add_argument("--formats", nargs="+", choices=FORMATS, default=FORMATS)
    args = parser.parse_args()
    for mode in args.formats:
        for model in args.models:
            if (Path("sweep") / (model + "-" + mode + ".json")).is_file():
                print("Already measured", model, mode, flush=True)
                continue
            run(model, mode)
