"""Check saved evidence and write the paired results as CSV."""

import csv
import hashlib
import json
import math
from pathlib import Path


def read(name):
    return json.loads(Path(name + ".json").read_text(encoding="utf8"))


def keyed(items):
    result = {item["id"]: item for item in items}
    assert len(items) == len(result)
    return result


q = keyed(read("qwen"))
o = keyed(read("onejev"))
c = keyed(read("control"))
assert (len(q), len(o), len(c)) == (12, 24, 36)
for group in (o, c):
    for r in group.values():
        x, y = r["logits"]
        assert x != y and math.isfinite(x) and math.isfinite(y)
        assert ("A" if x > y else "B") == r["choice"]
        assert abs(1 / (1 + math.exp(y - x)) - r["p_a"]) < 1e-6

for fmt, name in [
    ("roplu", "qwen"),
    ("choice", "qwen_choice"),
    ("choice_plain", "qwen_choice_plain"),
]:
    rows = keyed(read(name))
    assert set(rows) == set(q)
    for key, row in rows.items():
        full = fmt + "_" + key
        text = c[full]["prompt"]
        assert c[full]["expected"] == row["expected"] == key[-1]
        assert hashlib.sha256(text.encode()).hexdigest() == row["prompt_sha256"]
        if full in o:
            assert text == o[full]["prompt"]
            assert row["expected"] == o[full]["expected"]

families = list(dict.fromkeys(key[:-2] for key in q))
assert len(families) == 6
with open("pairs.csv", "w", encoding="utf8", newline="") as stream:
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(
        [
            "case",
            "target",
            "qwen_generated",
            "qwen_logits",
            "onejev_logits",
            "qwen_p_A_given_AB",
            "onejev_p_A_given_AB",
            "prompt_sha256",
        ]
    )
    for family in families:
        for letter in "AB":
            key = family + "_" + letter
            row = q[key]
            qlog = c["roplu_" + key]
            jlog = o["roplu_" + key]
            assert row["choice"] == qlog["choice"]
            writer.writerow(
                [
                    family,
                    letter,
                    row["choice"],
                    qlog["choice"],
                    jlog["choice"],
                    qlog["p_a"],
                    jlog["p_a"],
                    row["prompt_sha256"],
                ]
            )

for label, data, prefix in [
    ("Qwen generation", q, ""),
    ("Qwen logits", c, "roplu_"),
    ("OneJev logits", o, "roplu_"),
    ("OneJev choice", o, "choice_"),
    ("Qwen choice logits", c, "choice_"),
    ("Qwen choice plain logits", c, "choice_plain_"),
]:
    pairs = [
        [data[prefix + f + "_" + k]["choice"] == k for k in "AB"] for f in families
    ]
    print(
        label, sum(map(sum, pairs)), "/ 12,", sum(map(all, pairs)), "/ 6 complete pairs"
    )

chains = read("chains")
assert len(chains) == 6
for i in (0, 3):
    snap, restore, verify = chains[i : i + 3]
    assert all(t["count"] == 22 for t in (snap, restore, verify))
    assert verify["unknown"] == 2 and verify["parity"] is True
    assert restore["candidates"].count("VALID") == 1
    print("Qwen chain", restore["candidates"], restore["tools"], "parity verified")
