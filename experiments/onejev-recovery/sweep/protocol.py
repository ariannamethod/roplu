"""Fixed order of checkpoints and formats in the quantization study."""

MODELS = ("qwen", "qwen35", "tied")
FORMATS = ("bf16", "q8_0", "q6_k", "q5_0", "q4_k_m", "q4_0", "iq4_nl", "q3_k_m", "q2_k")
PURE = ("iq4_nl", "q4_0", "q5_0", "q8_0")
CLI_FORMATS = ("q4_0", "iq4_nl")
