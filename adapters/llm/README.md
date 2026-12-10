# adapter_llm

`LlmClient` adapters, selected by `LLM_MODE`. Build one with
`build_llm_client(settings.llm, usage_sink=..., clock=...)`. The package registers it as the
`default` entry point of group `t2s.llm` (`LLM_ENTRY_POINT_GROUP`); the app's composition root
resolves it from there (`app.llm.build_llm`), so the app never imports this package; every mode is wrapped in
`MeteredLlmClient`, which sends a `UsageRecord` per successful call to the `UsageSink`.

| `LLM_MODE` | Client | Network | Usage `source` |
| --- | --- | --- | --- |
| `live` | `TieredLlmClient`: each tier's adapter (`AnthropicLlmClient` or `OpenAiCompatLlmClient`) | yes | `live` |
| `record` | `RecordingLlmClient(TieredLlmClient)`: live, and writes recordings | yes | `live` |
| `replay` | `ReplayLlmClient`: recordings only; a miss raises `ReplayMissError` | no | `replay` |
| `fake` | `FakeLlmClient(fake_responses)` from `harness.core` | no | `fake` |

**Recordings** live in `LLM_REPLAY_DIR/<purpose>/<key>.json`. The key is a SHA-256 of the
canonical request JSON plus the tier's adapter and model ID, so editing a prompt, a schema or
the model ID misses until you re-record. Refresh deliberately; it calls the live API and costs
money:

```bash
LLM_API_KEY=... make record
```

**Adapters.** `LLM_SMALL_ADAPTER` and `LLM_FRONTIER_ADAPTER` pick each tier's: `anthropic` (the Messages API, `LLM_API_KEY`) or `openai_compat` (an on-prem server, below). Tiers may differ, e.g. a local small model with Anthropic for the frontier.

**Anthropic client.** Model IDs come only from `LLM_SMALL_MODEL` and `LLM_FRONTIER_MODEL`.
`response_schema` maps to `output_config.format` (structured output) and `effort` to
`output_config.effort`; sampling parameters are never sent. With
`LLM_FRONTIER_REFUSAL_FALLBACK=true`, frontier calls opt into server-side refusal fallback
(`fallbacks="default"`), so `LlmResponse.model` may name the model that actually answered.
Connection errors, timeouts, 429 and 5xx raise `LlmUnavailableError`; other 4xx raise
`LlmRequestError`. A refusal is a normal response with `stop_reason="refusal"`.

**On-prem client (`openai_compat`).** `OpenAiCompatLlmClient` speaks OpenAI's chat
completions API, which llama.cpp's `llama-server`, vLLM, Ollama, LM Studio and TGI all serve.
Every LLM call in the app goes through the `LlmClient` port, so switching a tier switches
every stage on it (router, IR, L2 SQL and repair, narration, explainers, drafting, agents).

- `LLM_<TIER>_BASE_URL`: the server's base ending in `/v1`; requests go to
  `<base>/chat/completions`. Each tier may use its own server. `LLM_<TIER>_MODEL` is the
  served model's name. `LLM_LOCAL_API_KEY`: the bearer key if the server has one.
- `system` becomes a system message; `stop` goes as `stop`; `response_schema` as
  `response_format` `json_schema`, which llama-server compiles into a grammar so the answer
  always parses. `effort` has no portable equivalent and is not sent.
- `finish_reason` maps to the port's words: `stop` -> `end_turn`, `length` -> `max_tokens`,
  `content_filter` -> `refusal`. A leading `<think>...</think>` block is dropped. Cached
  prompt tokens (`prompt_tokens_details.cached_tokens`) count as cache reads.
- Connection errors, timeouts, 408/409/429 and 5xx (503 while llama-server loads the model)
  are retried `LLM_MAX_RETRIES` times with backoff, then raise `LlmUnavailableError`; other
  4xx raise `LlmRequestError` with the server's message. Errors never carry the prompt.
- Costs: add the model to `LLM_PRICES_FILE` with zero prices (otherwise usage is recorded
  with an unknown cost and one warning per model).
- Recordings key on adapter and model too, so `make record` against the local server
  records replays for it.

Running llama.cpp for the app: see `docs/runbook/on-prem-llm.md`.
