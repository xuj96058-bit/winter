# Offline news topic model

Winter can attach a topic to each of up to eight selected news records. It sends only the headline, a short excerpt and publisher to a one-shot local process. The process receives numbered references. Winter maps verified outputs back to the source IDs. It restricts the output to earnings, company, macro, policy, industry, market or other. A topic is an AI annotation for review. It does not authorize trades, establish the reliability of a story, or predict returns.

The local adapter runs Qwen3.5-9B Q4_K_M on a Vulkan-capable GPU. The pinned weights and Windows x64 runtime total 5.72 GB. Allow at least 6.1 GB of free disk space to install them. The runtime selects a discrete GPU when available. [Official model](https://huggingface.co/Qwen/Qwen3.5-9B) · [Pinned quantization](https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/tree/3885219b6810b007914f3a7950a8d1b469d598a5) · [llama.cpp release](https://github.com/ggml-org/llama.cpp/releases/tag/b12927)

From the Winter installation folder, check the installation without downloading anything.

```powershell
engine\.venv\Scripts\python.exe -B engine/scripts/setup_winter_local_model.py
```

Add `--smoke` to verify one local inference on a synthetic earnings headline. Check the output for the topic `earnings` and source ID `setup-test`.

To install this optional model on a second Windows x64 machine with internet access, run the following command. The installer downloads the pinned artifacts using HTTPS, verifies SHA-256, and stores them under the local Winter installation. An interrupted download can resume when the remote host accepts HTTP range requests. Existing unverified files are preserved for inspection.

```powershell
engine\.venv\Scripts\python.exe -B engine/scripts/setup_winter_local_model.py --install
```

Inference uses an 8,192-token context, the model's non-thinking template, deterministic sampling and a field-specific output grammar. Each request can generate up to 256 tokens and times out after 150 seconds. The adapter verifies that llama.cpp offloaded model layers onto the GPU. The operating-system lock allows one inference process at a time. Department tools can send structured evidence and a list of permitted outputs through `choose_fields`. Receipts include the model digest, GPU and layer count on success. A failed or busy decision returns an empty choice set for the caller to handle.
