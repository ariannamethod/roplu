"""Convert OneJev with a single shared embedding, like its Qwen3.5 parent."""

import hashlib
import json
from pathlib import Path
import struct
import sys


def checked_embedding(directory):
    config = json.loads((directory / "config.json").read_bytes())
    if (
        not config["tie_word_embeddings"]
        or not config["text_config"]["tie_word_embeddings"]
    ):
        raise ValueError("OneJev does not declare tied embeddings")
    with (directory / "model.safetensors").open("rb") as source:
        (size,) = struct.unpack("<Q", source.read(8))
        header = json.loads(source.read(size))
        start = source.tell()
        a = header["lm_head.weight"]
        b = header["model.language_model.embed_tokens.weight"]
        if a["shape"] != b["shape"] or a["dtype"] != b["dtype"]:
            raise ValueError("Mismatched tensors")
        sha = hashlib.sha256()
        x, end = a["data_offsets"]
        y, other = b["data_offsets"]
        if end - x != other - y or end - x != 508559360:
            raise ValueError("Mismatched sizes")
        while x < end:
            n = min(end - x, 1024**2)
            source.seek(start + x)
            raw = source.read(n)
            source.seek(start + y)
            if len(raw) != n or raw != source.read(n):
                raise ValueError("Output weights differ from input embeddings")
            sha.update(raw)
            x += n
            y += n
        return sha.hexdigest()


def main():
    root = Path("llama.cpp-b8130").resolve()
    sys.path.insert(0, str(root))
    import convert_hf_to_gguf as converter

    digest = checked_embedding(Path("onejev_text"))
    print("Verified both BF16 matrices byte for byte", digest, flush=True)
    if digest != "2525b35961f90eb54a1b963d5f5f6c7282c0023f03ef6e7518d5e5f402f71ef7":
        raise ValueError("Unexpected embedding SHA-256")
    # Omit only the redundant output in this process. No upstream files change.
    original = converter.Qwen3_5TextModel.get_tensors

    def tied(self):
        dropped = 0
        for name, tensor in original(self):
            if name == "lm_head.weight":
                dropped += 1
            else:
                yield name, tensor
        if dropped != 1:
            raise ValueError("Missing or duplicate lm_head")

    converter.Qwen3_5TextModel.get_tensors = tied
    sys.argv = [
        str(root / "convert_hf_to_gguf.py"),
        "onejev_text",
        "--outfile",
        "tied-bf16.gguf",
        "--outtype",
        "bf16",
    ]
    converter.main()


if __name__ == "__main__":
    main()
