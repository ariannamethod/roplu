// NUL-delimited prompts. With a model argument also print the exact input IDs.
#include "llama.h"
#include <algorithm>
#include <iomanip>
#include <iostream>
#include <string>
#include <vector>

int main(int argc, char **argv) {
    if (argc > 2) return 1;
    ggml_backend_load_all_from_path("llama-b8130");
    llama_backend_init();
    auto params = llama_model_default_params();
    params.n_gpu_layers = 0;
    auto *model = llama_model_load_from_file(argc == 2 ? argv[1] : "model.gguf", params);
    if (!model) return 1;
    auto settings = llama_context_default_params();
    settings.n_ctx = 256;
    settings.n_batch = settings.n_ubatch = 32;
    settings.n_threads = settings.n_threads_batch = 1;
    auto *ctx = llama_init_from_model(model, settings);
    if (!ctx) return 2;
    const auto *vocab = llama_model_get_vocab(model);
    llama_token a, b;
    if (llama_tokenize(vocab, "A", 1, &a, 1, false, false) != 1 ||
        llama_tokenize(vocab, "B", 1, &b, 1, false, false) != 1 || a == b) return 3;
    std::string s;
    std::vector<llama_token> ids(256);
    while (std::getline(std::cin, s, '\0')) {
        int n = llama_tokenize(vocab, s.data(), s.size(), ids.data(), ids.size(), true, true);
        if (n <= 0 || n > 256) return 4;
        llama_memory_clear(llama_get_memory(ctx), true);
        for (int i = 0; i < n; i += 32) {
            auto batch = llama_batch_get_one(ids.data() + i, std::min(32, n - i));
            if (llama_decode(ctx, batch) != 0) return 5;
        }
        const float *v = llama_get_logits_ith(ctx, -1);
        if (!v) return 6;
        std::cout << std::setprecision(9) << v[a] << ' ' << v[b];
        if (argc == 2) {
            std::cout << ' ' << a << ' ' << b;
            for (int i = 0; i < n; ++i) std::cout << ' ' << ids[i];
        }
        std::cout << std::endl;
    }
    llama_free(ctx);
    llama_model_free(model);
    llama_backend_free();
}
