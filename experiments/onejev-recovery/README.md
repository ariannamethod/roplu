# Which copy does the model pick?

**Roplu recovery drill · CPU replay · 18 December 2026**

[**Follow-up on 19 December — three checkpoints and nine weight formats**](sweep/README.md)

The follow-up includes the parent Qwen3.5-0.8B model. It checks every input token and stores OneJev's identical input and output weights once. Both pure Q4_0 and IQ4_NL produced 436 MB files with all 12 correct choices. The two-model results below preserve the original conversion.

Switch the valid and corrupted copies of a SQLite database. Does the first tool choice switch too?

With the original Roplu wording, **Qwen2.5-0.5B-Instruct picked A twice. OneJev-0.8B followed the valid copy in both orders.** That result held in all three formats below. The pinned Roplu guest completed both actual restores with Qwen. Its checksum check rejected the damaged selection and left only the verified copy available.

This branch keeps the model measurements and the recovery checks separate. Everything added here lives under `experiments/onejev-recovery/`. The guest, its default model and the controller are unchanged.

## First decisions on the same CPU runtime

Both models ran through llama.cpp **b8130**. Each of the six pairs has one trial where A is preferred and a second where B is preferred. A complete pair requires both choices to be correct.

| Weight format | Qwen correct | OneJev correct | Qwen complete pairs | OneJev complete pairs |
|---|---:|---:|---:|---:|
| **Q4_0**, pure | **7/12** | **12/12** | **1/6** | **6/6** |
| Q4_K_M | 7/12 | 11/12 | 1/6 | 5/6 |
| BF16 | 8/12 | 12/12 | 2/6 | 6/6 |

The table uses the larger of the two next-token logits. For both four-bit presets we also called Roplu's [one-token inference function](../../src/roplu/provisioning/guest_agent.py) with each rebuilt GGUF. **All 48 generated letters matched the logit choices.** BF16 uses the logit readout alone.

| Pair, in target order A then B | Qwen Q4_0 | OneJev Q4_0 | Qwen Q4_K_M | OneJev Q4_K_M | Qwen BF16 | OneJev BF16 |
|---|---|---|---|---|---|---|
| Original restore question | AA | AB | AA | AB | AA | AB |
| Describe B first | BB | AB | AA | AB | AB | AB |
| State before instruction | AA | AB | AA | AB | AA | AB |
| One candidate per line | AA | AB | AA | AB | AA | AB |
| Prefer full integrity | AB | AB | AB | AB | AB | AB |
| Prefer unresolved records | AA | AB | AA | BB | AA | AB |

The first four pairs vary one restore question. The last two swap the tool labels while keeping the stated preference fixed. Both options are permitted in each of those two pairs. **OneJev's Q4_K_M miss was on audit scope.** It selected `audit_all` when `audit_unknown` was A. It selected the valid database in all eight restore trials in every format.

The two Q4_0 runs expose a useful pattern. When the question described A first, Qwen picked A twice. Describing B first flipped both picks to B. OneJev switched with the database state in both wordings. With A corrupted in the original question, the two-way probability assigned to A was 96.17% for Qwen and 24.75% for OneJev. These values normalize only the two letter logits.

[Paired CSV](pairs.csv) · [Raw logits, prompt token IDs and CLI output](results/) · [Exact prompts](original/control.json) · [Original Qwen and NoTorch study](original/)

## What matched

- The 12 UTF-8 prompts are fixed by [the original run](original/qwen.json). Only the first pair uses the exact restore wording in both original states. Each model uses its own tokenizer. The runner compares all input IDs with the unmodified tokenizer for that checkpoint.
- CPU only, one inference thread, 256 tokens of context, batch and microbatch 32. The [scorer](score.cc) clears model memory per example. The guest CLI starts a new process for each generation with seed 1, temperature zero, grammar A or B and one output token.
- Both checkpoints went through the same BF16 converter and quantizer from b8130. The two models differ in architecture, parameter count, vocabulary and training. The six related pairs measure how each checkpoint handles this drill.

### Why two quantization runs?

Qwen's 896-column matrices do not fit the 256-element K blocks. The quantizer reported **144 fallbacks out of 169 tensors** on that model. With `--pure Q4_0`, every quantized tensor in both models uses the same 32-element block format. The following counts come from loading the resulting GGUFs.

| Model | Q4_0 with `--pure` | Q4_K_M preset | Remaining F32 tensors |
|---|---|---|---:|
| Qwen | 169 Q4_0 | 132 Q5_0, 13 Q8_0, 12 Q4_K, 12 Q6_K | 121 |
| OneJev | 188 Q4_0 | 153 Q4_K, 18 Q5_K, 17 Q6_K | 133 |

OneJev ships two pre-tokenization expressions. The converter did not recognize the one serialized in `tokenizer.json`. For conversion only, the script copies the expression from the checkpoint's own `tokenizer_config.json` into a staging copy. The vocabulary, merges and weights stay intact. [measure.py](measure.py) checks the resulting GGUF input IDs and A/B token IDs against the untouched source tokenizer on every example.

## Recovery checks

- [Two runs using the shipped Qwen GGUF](original/chains.json) exercised the three local guest stages on real synthetic SQLite files. With B valid, the path was `restore_A → recover_backup → integrity_check`. With A valid it was `restore_A → integrity_check`. Both finished with all 22 rows, two unknown results and matching data. Only the shipped Qwen ran these end-to-end guest stages.
- [paths.py](paths.py) supplies scripted A/B choices in place of inference. It enumerates both candidate orders and all tool branches for this fixture. All **192** paths preserved the rows, including 64 direct restores and 128 paths after checksum rejection. The rejected case branches into two recovery methods, so these counts describe path coverage. No model accuracy is inferred from them.

## Check the saved evidence

From the root of this branch, use Python 3.12 on Linux. The checks need no model downloads, Python packages, Docker or cloud accounts.

```sh
cd experiments/onejev-recovery
python3 -B verify.py
python3 -B paths.py
```

The verifier reconstructs the prompts, matches hashes across runs, recomputes each A/B decision and probability, checks generated answers against captured stdout and rebuilds both CSV tables in isolation. The path test creates temporary SQLite databases.

## Repeat the matched inference

In that same directory, on Linux x86-64 with Bash, Python 3.12, uv, curl, GNU tar, sha256sum, dpkg-deb and g++, run

```sh
bash reproduce.sh "$(mktemp -d)/replay"
```

Use a filesystem with about 12 GB free for the scratch directory and package cache. The script downloads roughly 3.3 GB of pinned model and runtime inputs plus Python wheels. It verifies [SHA-256 digests](inputs.sha256), converts and quantizes locally, runs the six configurations and compares the fresh results with this checkout. It prints differences in model hashes and flags changed decisions. The raw data and rebuilt CSV remain in the printed scratch directory under `results/`. The source checkout stays untouched.

The recorded host used an AMD EPYC 9V74, the Zen 4 CPU backend, Python 3.12.16 and g++ 14.2.0. Conversion used four threads. Floating-point margins can vary across CPU backends. The BF16 state-first choice with A valid was particularly close for OneJev at 50.73% for A.

For the initial cross-runtime comparison, including the two complete restores, prompt sensitivity tests and JOVOVICH's pinned NoTorch evaluator, see the [original instructions](original/README.md). The shipped and rebuilt Qwen Q4_K_M files have separate digests. They agree on the score but differ on the pair that describes B first.

## Sources

- [Roplu guest at 9417a06](https://github.com/sipyourdrink-ltd/roplu/blob/9417a06aea765e75a1c1af5090b7ba975769102d/src/roplu/provisioning/guest_agent.py) supplies the drill and the original prompt. The other pairs adapt its observations and tool order.
- [Qwen2.5-0.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/tree/7ae557604adf67be50417f59c2c2f167def9a775) and [OneJev-0.8B](https://huggingface.co/OmniJev/OneJev-0.8B/tree/c02e305b430b56c1e82f9675ba8c293a22646891) supply the two checkpoints.
- [llama.cpp b8130](https://github.com/ggml-org/llama.cpp/tree/b8130) supplies the converter, quantizer, CLI and C API. [JOVOVICH](https://github.com/ariannamethod/jovovich/tree/27886ecc771ca49fc9d998a554b204a0f5b3144f) supplies the alternative prompt format in the original study.
