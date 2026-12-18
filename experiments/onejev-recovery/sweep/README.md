# How small can the decision model go?

**19 December 2026 · [Roplu recovery drill](../README.md) · llama.cpp b8130 on CPU**

**OneJev-0.8B made 12/12 preferred choices in both pure Q4_0 and pure IQ4_NL. Each GGUF is 435,887,872 bytes.** These are the smallest OneJev files in this sweep that got all six pairs right in both orders.

The [pinned guest](../../../src/roplu/provisioning/guest_agent.py) downloads a 491,400,032-byte Qwen2.5-0.5B-Instruct file. Each four-bit OneJev candidate is **55.5 MB smaller (11.3%)**. Rebuilding Qwen2.5 itself in pure Q4_0 produced a smaller file still at 284.1 MB and scored 7/12. Sizes below refer to files on disk.

## Nine formats, three checkpoints

Each model column gives correct decisions out of 12 and file size in decimal MB. OneJev's last two columns count pairs with both choices correct and show its smallest signed margin (expected letter's logit minus the other letter's logit). A negative margin means the model missed that case.

| Format | Qwen2.5 0.5B | Qwen3.5 0.8B | OneJev 0.8B | OneJev pairs | OneJev min. margin |
|---|---:|---:|---:|---:|---:|
| BF16 | 8/12 · 994.2 | 7/12 · 1516.7 | 12/12 · 1516.7 | 6/6 | +0.0292 |
| Q8_0 | 8/12 · 531.1 | 7/12 · 811.8 | 12/12 · 811.8 | 6/6 | +0.0885 |
| Q6_K | 8/12 · 505.7 | 6/12 · 629.7 | 12/12 · 629.7 | 6/6 | +0.0038 |
| Q5_0 | 7/12 · 345.8 | 6/12 · 529.9 | 10/12 · 529.9 | 4/6 | -0.1221 |
| Q4_K_M | 7/12 · 397.8 | 7/12 · 527.5 | 11/12 · 527.5 | 5/6 | -0.2774 |
| **Q4_0** | 7/12 · 284.1 | 8/12 · 435.9 | 12/12 · 435.9 | 6/6 | +0.1987 |
| **IQ4_NL** | 7/12 · 284.1 | 6/12 · 435.9 | 12/12 · 435.9 | 6/6 | +0.2387 |
| Q3_K_M | 6/12 · 355.5 | 5/12 · 464.8 | 9/12 · 464.8 | 3/6 | -0.2724 |
| Q2_K | 6/12 · 338.6 | 6/12 · 395.8 | 6/12 · 395.8 | 0/6 | -0.8424 |

[Full table](summary.csv) · [All 324 A/B decisions](decisions.csv) · [Raw runs with token IDs and tensor counts](results/) · [Offline verifier](check.py)

The file prefixes `qwen`, `qwen35` and `tied` refer to the three checkpoints in table order. Each saw the [same 12 prompts](../original/qwen.json) as in the earlier experiment. Four pairs vary the wording or layout of the database question. The last two swap tool labels for integrity checks and audit scope. Both tools are permitted in each of these last two pairs. We score the preference expressed in the prompt. Only the original pair uses the two exact restore observations from the drill.

## What changed

- **Same architecture and input.** The parent Qwen3.5-0.8B and OneJev saw identical token IDs on every prompt. Their file sizes differ by 7,840 bytes per format. In BF16 the parent chose A on 11/12 questions. OneJev changed five of those picks to B. In pure Q4_0 the parent handled both orders of the original question and the B-first wording. OneJev also handled the two other restore wordings and both tool preferences.
- **Same storage, two encodings.** Q4_0 and IQ4_NL use [18 bytes per block of 32 weights](https://github.com/ggml-org/llama.cpp/blob/b8130/ggml/src/ggml-common.h). For each model the two files match in size to the byte. The Qwen3.5 parent went from 8/12 with Q4_0 to choosing A throughout with IQ4_NL (6/12). OneJev kept all 12 choices. OneJev's closest decision in Q4_0 was `audit_B` (+0.199). In IQ4_NL it was `state_first_A` (+0.239). Q6_K also got 12/12, with a margin of just +0.0038 on `audit_A`.
- **More bits did not always help.** OneJev in Q5_0 missed `state_first_A` and `audit_A`. Its Q3_K_M file took 28.9 MB more than Q4_0 and missed three cases. Q2_K saved 40.1 MB versus Q4_0, but both Qwens always chose A and OneJev always chose B. All three scored 6/12 and none completed a pair.
- **First choice and recovery are separate.** On Q4_K_M, OneJev selected the valid copy on all eight restore questions. Its one error was choosing an audit of all rows when the prompt preferred the unresolved records. The previous [two full guest runs](../original/chains.json) used the shipped Qwen model. [Scripted SQLite path coverage](../paths.py) remains separate from this model check.

## Why the OneJev file shrank

The [OneJev checkpoint](https://huggingface.co/OmniJev/OneJev-0.8B/tree/c02e305b430b56c1e82f9675ba8c293a22646891) declares tied embeddings and serializes two identical matrices for input and output. Its [Qwen3.5 parent](https://huggingface.co/Qwen/Qwen3.5-0.8B/tree/2fc06364715b967f1860aea9cf38778875588b17) stores the matrix once. [tie.py](tie.py) checks the flags, shape, dtype, byte count, exact contents and SHA-256 before skipping the redundant output during conversion. The original checkpoint remains untouched. Both 0.8B files now have 320 tensors and matching tensor type counts at each format.

| OneJev format | [First conversion](../results/) | Shared matrix | A/B logits compared with first conversion |
|---|---:|---:|---|
| BF16 | 2,025,295,680 B | 1,516,736,256 B | All 24 identical |
| Pure Q4_0 | 578,920,256 B | 435,887,872 B | All 24 identical |
| Q4_K_M | 670,527,296 B | 527,494,912 B | Logits changed, all 12 picks stayed the same |

For Q4_K_M, [the quantizer](https://github.com/ggml-org/llama.cpp/blob/b8130/src/llama-quant.cpp#L207) treats the shared embedding as the output tensor. On OneJev it uses Q6_K for that matrix. With two copies it used Q4_K for the input and Q6_K for the output. The tied Q4_K_M file is a distinct conversion.

## Reading the scores

The same CPU scorer reads A and B directly from the last prompt position with a cleared model state per trial. The [CLI check](letters.py) verifies the GGUF hash against the scorer run and calls the guest's one-token generation function on every prompt in Q4_0 and IQ4_NL. Each call starts a fresh process. All 72 outputs matched the logit choices. They are saved as `*-cli.json`.

The value `p_a_given_ab` normalizes only the two letter logits. A flip compares a choice with the same checkpoint's BF16 decision, whether that flip helped or hurt. The prompts are related diagnostics with shared vocabulary. The results cover this recovery exercise.

Q4_0, IQ4_NL, Q5_0 and Q8_0 use `--pure`. K presets can mix tensor types. The 896-wide Qwen2.5 layers trigger fallback types where a tensor cannot be divided into 256-element blocks. For example, its Q2_K preset contains no Q2_K tensors and is larger than its pure Q4_0 file. Consult `tensor_types` in each [JSON record](results/) for the actual inventory.

## Reproduce

Start in `experiments/onejev-recovery` on the experiment branch. The first command checks the saved evidence with only Python 3.12 and the checkout. The second downloads and rebuilds the three models in a new scratch directory.

```sh
python3 -B sweep/check.py
bash reproduce.sh "$(mktemp -d)/replay" sweep
```

Use Linux x86-64 with Bash, Python 3.12, uv, curl, GNU tar, sha256sum, dpkg-deb and g++. Allow roughly 15 GB free. The script verifies [checkpoint and runtime hashes](../inputs.sha256) and [parent hashes](parent.sha256). It uses the [same OneJev tokenizer staging step](../README.md#why-two-quantization-runs) and compares every GGUF token sequence with its original source tokenizer. It keeps the three BF16 sources and replaces temporary quantized files with their evidence after each measurement. By default the CLI check rebuilds each four-bit control. It can also reuse matching files with `--gguf-dir`.

The host used an AMD EPYC 9V74, Python 3.12.16, g++ 14.2.0 and the Zen 4 CPU backend. Each quantization starts from BF16 with four threads. Each inference uses one thread, a 256-token context and batch and microbatch sizes of 32. The CLI uses seed 1, temperature zero and an A/B grammar. Only the CLI check generates text.

The [controller](../../../src/roplu/provisioning/guest.py) verifies the model name and digest specified by the guest. A deployment with different weights would need its own pinned model identity. This experiment leaves the deployed profile, checksum checks and recovery policy intact.
