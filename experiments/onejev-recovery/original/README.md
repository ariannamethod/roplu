# Roplu recovery drill | Paired CPU check

18 December 2026 · Arianna Method · local synthetic data

**What happens when the good database changes places?** With the original Roplu instruction, Qwen chose A in both orders. OneJev switched from A to B. Both end-to-end Qwen restores succeeded because the checksum check caught the damaged selection and the recovery path used the remaining copy.

## First decisions

Each cell gives the choices in two trials. The correct answer is A in the first trial and B in the second. The same UTF-8 prompt goes to each model. See `pairs.csv` for prompt hashes and scores, `onejev.json` for prompt text, and `control.json` for the independent readout on Qwen.

| Pair | Qwen generated | Qwen A/B logits | OneJev A/B logits |
|---|---|---|---|
| Restore, original Roplu wording | A A | A A | A B |
| Restore, B described first | B B | B B | A B |
| Restore, state before instruction | A A | A A | A B |
| Restore, one line per candidate | A A | A A | A B |
| Prefer full integrity, swap tools | A B | A B | A B |
| Prefer unresolved records, swap tools | A A | A A | A B |
| Correct choices | 7/12 | 7/12 | 12/12 |
| Both orders correct | 1/6 | 1/6 | 6/6 |

The first four pairs test variants of one decision. The last two test preferences stated by the drill. Both integrity checks and both audit scopes are allowed. The score measures the requested preference. Only the first pair repeats the exact two original restore questions. These are six diagnostic pairs with shared vocabulary and state.

With A damaged and B valid, the two-way probability for A was 97.73% on Qwen and 28.43% on OneJev. With A valid and B damaged it was 98.03% and 59.99% respectively. OneJev's closest call was 50.60% for A on the state-first variant. The probabilities normalize only the A and B logits.

## Two complete Qwen restores

The local Python guest ran all three stages twice with real SQLite files and the pinned Qwen runtime. Each stage used its own temporary directory. The controller's mission and output validators checked the synthetic reports. See `chains.json` for the traces.

| Good copy | Restore path | Final check |
|---|---|---|
| B | restore_A → recover_backup → integrity_check | 22 rows, two unknown, parity true |
| A | restore_A → integrity_check | 22 rows, two unknown, parity true |

OneJev ran only the paired decision checks. No cloud provisioning or Docker execution was involved. The checkpoint, tokenizer, arithmetic and runtime all differ across the two setups. Changing Qwen's readout from constrained generation to raw A/B logits preserved all 12 of its original decisions.

## Prompt sensitivity

A separate prompt wraps the same state in JOVOVICH's choice format and asks which tool follows the instruction. OneJev scored 11/12. It missed the reordered case with A valid. Qwen's single-token CLI yielded an end-of-text marker on all 12 with that wrapper, including a repeat without the empty thinking block. The corresponding JSON stores null for an invalid choice. Direct A/B scoring of Qwen under both alternative wrappers chose A throughout, 6/12 each. These variants are excluded from the table above.

## Verify the saved run

Run `python3 summarize.py` in this directory. It checks the saved predictions, equal prompt hashes, two-way probabilities and final parity, then regenerates `pairs.csv`. No models or network are needed for this step.

## Repeat inference

The measured environment was Linux x86-64, AMD EPYC 9V74, Python 3.12.16 and SQLite 3.55.0. Use a separate scratch directory for downloads and outputs. Setup downloads roughly 2.8 GB of model and runtime assets plus source and build dependencies. Allow room for the converted 2.01 GB text GGUF too.

From this directory in the fork, start a fresh shell session for the original run with

```sh
lab=$(cd .. && pwd)
export PYTHONPATH="$lab/../../src"
work=$(mktemp -d)
cp ./*.py INPUTS.sha256 ../score.cc "$work/"
cd "$work"
```

1. The fork already contains [Roplu](https://github.com/sipyourdrink-ltd/roplu/tree/9417a06aea765e75a1c1af5090b7ba975769102d) at the required revision. The run used the identical guest program on [the PR branch](https://github.com/ariannamethod/roplu/commit/f5cc805eeb88c2d3d9307a09a0ec48d1f105e1f2). The script verifies its SHA-256. Use [the three pinned assets](https://github.com/sipyourdrink-ltd/roplu/blob/9417a06aea765e75a1c1af5090b7ba975769102d/docs/guest-agent.md#verify-the-downloads). Name them `model.gguf`, `llama.tar.gz` and `gomp.deb` here. Verify their digests before extraction.
2. Place [JOVOVICH](https://github.com/ariannamethod/jovovich/tree/27886ecc771ca49fc9d998a554b204a0f5b3144f) in `jovovich/` and initialize the pinned [NoTorch](https://github.com/ariannamethod/notorch/tree/622a29d999cd258bb0db153d0377d723a51561bd) submodule. Download `config.json`, `model.safetensors` and `tokenizer.json` from [OneJev-0.8B](https://huggingface.co/OmniJev/OneJev-0.8B/tree/c02e305b430b56c1e82f9675ba8c293a22646891) into this directory. This uses the original checkpoint. The JOVOVICH manifest pins the converted files.
3. For the extra Qwen control, place [llama.h](https://github.com/ggml-org/llama.cpp/blob/b8130/include/llama.h) and the headers from [ggml/include](https://github.com/ggml-org/llama.cpp/tree/b8130/ggml/include) under `inc/`.

```sh
set -eu
python3 -B -c 'from replay import check_guest; check_guest()'
tar -xzf llama.tar.gz
dpkg-deb -x gomp.deb deps
python3 -B replay.py chains
python3 -B replay.py qwen
python3 -B replay.py qwen_choice
python3 -B replay.py qwen_choice_plain

sha256sum -c INPUTS.sha256
uv pip install --target ./blas scipy-openblas32==0.3.34.481.6 --only-binary :all:
blas="$PWD/blas/scipy_openblas32"
nt=jovovich/deps/notorch
make -C "$nt" qwen35_to_gguf qwen35_tokenize
make -C "$nt" qwen35_eval \
  BLAS_FLAGS="-DUSE_BLAS -I$blas/include -Dcblas_sgemm=scipy_cblas_sgemm -Dcblas_sgemv=scipy_cblas_sgemv -Dcblas_sger=scipy_cblas_sger" \
  BLAS_LIBS="-L$blas/lib -Wl,-rpath,$blas/lib -lscipy_openblas"
"$nt/qwen35_to_gguf" --tokenizer tokenizer.json tokenizer.gguf
"$nt/qwen35_to_gguf" . onejev.gguf
OPENBLAS_NUM_THREADS=4 python3 -B replay.py onejev

export LD_LIBRARY_PATH="$PWD/llama-b8130:$PWD/deps/usr/lib/x86_64-linux-gnu"
g++ -std=c++17 -O2 -Iinc score.cc -Lllama-b8130 -lllama -lggml -lggml-base -o score
python3 -B control.py
python3 summarize.py
```

Qwen2.5-0.5B-Instruct runs Q4_K_M in llama.cpp b8130, one CPU thread, 256-token context, batch 32, seed 1, temperature zero, one generated token constrained to A/B. The control reads logits from the same GGUF with a fresh KV state per row. OneJev-0.8B uses NoTorch's F32 text forward pass in chunks of 32, with the native weights and A/B output slots 32 and 33.

Prompt credits go to [Roplu guest_agent.py](https://github.com/sipyourdrink-ltd/roplu/blob/9417a06aea765e75a1c1af5090b7ba975769102d/src/roplu/provisioning/guest_agent.py) and [JOVOVICH prepare.aml](https://github.com/ariannamethod/jovovich/blob/27886ecc771ca49fc9d998a554b204a0f5b3144f/aml/prepare.aml). The paired variants and the choice wrapper adapt those prompts for this comparison. See the [Roplu notice](../../../NOTICE), [Roplu license](../../../LICENSE) and [JOVOVICH license](LICENSE-jovovich).
