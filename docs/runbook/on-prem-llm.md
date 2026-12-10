# Running the app on an on-prem LLM (llama.cpp)

The app talks to llama.cpp's `llama-server` through its OpenAI-compatible API
(`/v1/chat/completions`). Nothing else from llama.cpp is needed.

## 1. Install llama.cpp

On macOS (development):

```bash
brew install llama.cpp
```

On a Linux GPU server, use the official container (`ghcr.io/ggml-org/llama.cpp:server-cuda`)
or build from source with CUDA. Confirm with `llama-server --version`.

## 2. Pick models

Two tiers. Each needs a GGUF file of an instruction-tuned model with a chat template:

| Tier | Used for | Suggested size |
| --- | --- | --- |
| small (`LLM_SMALL_*`) | routing, query IR, drafting, narration | 7–14B (e.g. a Qwen2.5 or Llama 3.x instruct, Q4_K_M or better) |
| frontier (`LLM_FRONTIER_*`) | L2 SQL and repair, agents, explainers | 32B+ if the hardware allows |

Both tiers may point at the same server and model while you try it out. Get the models
approved by your security team before downloading.

## 3. Start the server

The app's API already uses port 8080 (llama-server's default), so give llama-server its own:

```bash
llama-server -m /models/<small-model>.gguf --alias <small-model> \
  --host 0.0.0.0 --port 8081 --ctx-size 16384 --jinja --api-key "$LLAMA_API_KEY"
```

- `--alias` is the name the app sends as the model (`LLM_SMALL_MODEL`).
- `--ctx-size` must hold the app's largest prompt (retrieved cards plus schema); 16k is a
  safe start. A prompt that doesn't fit comes back as HTTP 400, shown in the app's logs.
- `--jinja` uses the model's own chat template.
- `--api-key` is optional; set the same value as `LLM_LOCAL_API_KEY`.
- A second model for the frontier tier runs as a second server (say port 8082).

Check it answers:

```bash
curl -s http://<llm-host>:8081/v1/models
```

## 4. Point the app at it

In `.env`:

```
LLM_MODE=live
LLM_SMALL_ADAPTER=openai_compat
LLM_SMALL_MODEL=<small-model>
LLM_SMALL_BASE_URL=http://<llm-host>:8081/v1
LLM_FRONTIER_ADAPTER=openai_compat
LLM_FRONTIER_MODEL=<frontier-model>
LLM_FRONTIER_BASE_URL=http://<llm-host>:8082/v1
LLM_LOCAL_API_KEY=<the --api-key, or empty>
```

Add both models to `config/llm_prices.toml` with zero prices, so costs read 0 instead of
unknown:

```toml
[models."<small-model>"]
input_per_mtok = "0"
output_per_mtok = "0"
```

Restart the API and workers. Then run the golden set (`make eval`) to see how the local
models score against the baseline before anyone relies on the answers.

## Notes

- Structured answers (the query IR and other JSON) use `response_format` with a JSON schema;
  llama-server compiles it into a grammar, so they always parse. Very large schemas make
  the first request slower while the grammar builds.
- While llama-server loads a model it answers 503; the app retries with backoff
  (`LLM_MAX_RETRIES`), then reports the model as unavailable.
- Keep `LLM_TIMEOUT_S` above the slowest generation you expect on your hardware.
