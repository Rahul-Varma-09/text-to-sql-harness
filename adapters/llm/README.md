# adapter_llm

`LlmClient` adapters, selected by `LLM_MODE`. Build one with
`build_llm_client(settings.llm, usage_sink=..., clock=...)`. The package registers it as the
`default` entry point of group `t2s.llm` (`LLM_ENTRY_POINT_GROUP`); the app's composition root
resolves it from there (`app.llm.build_llm`), so the app never imports this package; every mode is wrapped in
`MeteredLlmClient`, which sends a `UsageRecord` per successful call to the `UsageSink`.

| `LLM_MODE` | Client | Network | Usage `source` |
| --- | --- | --- | --- |
| `live` | `AnthropicLlmClient` | yes | `live` |
| `record` | `RecordingLlmClient(AnthropicLlmClient)`: live, and writes recordings | yes | `live` |
| `replay` | `ReplayLlmClient`: recordings only; a miss raises `ReplayMissError` | no | `replay` |
| `fake` | `FakeLlmClient(fake_responses)` from `harness.core` | no | `fake` |

**Recordings** live in `LLM_REPLAY_DIR/<purpose>/<key>.json`. The key is a SHA-256 of the
canonical request JSON plus the tier's adapter and model ID, so editing a prompt, a schema or
the model ID misses until you re-record. Refresh deliberately; it calls the live API and costs
money:

```bash
LLM_API_KEY=... make record
```

**Live client.** Model IDs come only from `LLM_SMALL_MODEL` and `LLM_FRONTIER_MODEL`.
`response_schema` maps to `output_config.format` (structured output) and `effort` to
`output_config.effort`; sampling parameters are never sent. With
`LLM_FRONTIER_REFUSAL_FALLBACK=true`, frontier calls opt into server-side refusal fallback
(`fallbacks="default"`), so `LlmResponse.model` may name the model that actually answered.
Connection errors, timeouts, 429 and 5xx raise `LlmUnavailableError`; other 4xx raise
`LlmRequestError`. A refusal is a normal response with `stop_reason="refusal"`.
