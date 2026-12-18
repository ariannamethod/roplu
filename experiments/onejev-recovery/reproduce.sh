#!/usr/bin/env bash
# Linux x86-64. Run from the checkout, with a new scratch directory as argument.
set -euo pipefail
lab=$(cd "$(dirname "$0")" && pwd)
: "${1:?usage: bash reproduce.sh /path/to/new/scratch-directory}"
study=${2:-matched}
if [[ "$study" != matched && "$study" != sweep ]]; then
    echo "Use matched or sweep as the second argument" >&2
    exit 2
fi
mkdir -- "$1"
cd -- "$1"
echo "Scratch directory: $PWD"
export PYTHONPATH="$lab/../../src"
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
export HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=4

download() {
    curl --fail --show-error --silent --location --retry 3 --proto '=https' "$1" -o "$2"
}
download https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/tags/b8130 b8130.tar.gz
download https://github.com/ggml-org/llama.cpp/releases/download/b8130/llama-b8130-bin-ubuntu-x64.tar.gz llama.tar.gz
download https://deb.debian.org/debian/pool/main/g/gcc-14/libgomp1_14.2.0-19_amd64.deb gomp.deb
mkdir qwen onejev onejev_text
for f in config.json tokenizer_config.json tokenizer.json model.safetensors; do
    download "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/resolve/7ae557604adf67be50417f59c2c2f167def9a775/$f" "qwen/$f"
    download "https://huggingface.co/OmniJev/OneJev-0.8B/resolve/c02e305b430b56c1e82f9675ba8c293a22646891/$f" "onejev/$f"
done
sha256sum -c "$lab/inputs.sha256"
if [[ "$study" == sweep ]]; then
    mkdir qwen35
    base=https://huggingface.co/Qwen/Qwen3.5-0.8B/resolve/2fc06364715b967f1860aea9cf38778875588b17
    for f in config.json tokenizer_config.json tokenizer.json model.safetensors.index.json model.safetensors-00001-of-00001.safetensors; do
        download "$base/$f" "qwen35/$f"
    done
    sha256sum -c "$lab/sweep/parent.sha256"
fi
tar -xzf b8130.tar.gz
tar -xzf llama.tar.gz
dpkg-deb -x gomp.deb deps
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python --only-binary :all: -r "$lab/requirements.txt"
# Use the regex declared by OneJev itself. Preserve the original tokenizer for validation.
ln onejev/{config.json,tokenizer_config.json,model.safetensors} onejev_text/
.venv/bin/python - <<'PY'
import json
from pathlib import Path
data = json.loads(Path("onejev/tokenizer.json").read_bytes())
config = json.loads(Path("onejev/tokenizer_config.json").read_bytes())
data["pre_tokenizer"]["pretokenizers"][0]["pattern"]["Regex"] = config["pretokenize_regex"]
Path("onejev_text/tokenizer.json").write_text(json.dumps(data, ensure_ascii=False))
PY
export LD_LIBRARY_PATH="$PWD/llama-b8130:$PWD/deps/usr/lib/x86_64-linux-gnu"
g++ -std=c++17 -O2 -Illama.cpp-b8130/include -Illama.cpp-b8130/ggml/include \
    "$lab/score.cc" -Lllama-b8130 -lllama -lggml -lggml-base -o score
if [[ "$study" == sweep ]]; then
    for m in qwen qwen35; do
        .venv/bin/python llama.cpp-b8130/convert_hf_to_gguf.py "$m" --outfile "$m-bf16.gguf" --outtype bf16
    done
    .venv/bin/python "$lab/sweep/tie.py"
    export OMP_NUM_THREADS=1
    .venv/bin/python "$lab/sweep/run.py"
    .venv/bin/python "$lab/sweep/letters.py"
    .venv/bin/python "$lab/sweep/check.py" sweep
    exit 0
fi
for m in qwen onejev_text; do
    .venv/bin/python llama.cpp-b8130/convert_hf_to_gguf.py "$m" --outfile "$m-bf16.gguf" --outtype bf16
    ./llama-b8130/llama-quantize "$m-bf16.gguf" "$m-q4_k_m.gguf" Q4_K_M 4
    ./llama-b8130/llama-quantize --pure "$m-bf16.gguf" "$m-q4_0.gguf" Q4_0 4
done
export OMP_NUM_THREADS=1
.venv/bin/python "$lab/measure.py"
.venv/bin/python "$lab/verify.py" results
