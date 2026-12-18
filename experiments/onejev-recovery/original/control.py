"""Read the same Qwen GGUF with binary logit selection, bypassing generation."""

import json
import math
from pathlib import Path
import subprocess
from replay import cases, prompt, check_guest

check_guest()
rows = [
    dict(id=fmt + "_" + name, prompt=prompt(obs, tools, fmt), expected=expected)
    for fmt in ["roplu", "choice", "choice_plain"]
    for name, obs, tools, expected in cases()
]
data = "".join(r["prompt"] + "\0" for r in rows)
proc = subprocess.run(
    ["./score"], input=data, stdout=subprocess.PIPE, text=True, check=True
)
for row, line in zip(rows, proc.stdout.splitlines(), strict=True):
    x, y = map(float, line.split())
    assert math.isfinite(x) and math.isfinite(y) and x != y
    row.update(
        choice="A" if x > y else "B", logits=[x, y], p_a=1 / (1 + math.exp(y - x))
    )
    print(row["id"], row["choice"], round(row["p_a"], 5))
Path("control.json").write_text(json.dumps(rows, indent=2) + "\n")
