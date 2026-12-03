"""Record/replay: hit, miss, keying and file layout."""

import json
from pathlib import Path

import pytest

from adapter_llm import CassetteKeys, CassetteStore, RecordingLlmClient, ReplayLlmClient
from harness.core import FakeLlmClient, LlmMessage, LlmRequest, LlmTier, ReplayMissError

ADAPTERS = {LlmTier.SMALL: "anthropic", LlmTier.FRONTIER: "anthropic"}
MODELS: dict[LlmTier, str | None] = {LlmTier.SMALL: "small-a", LlmTier.FRONTIER: "big-a"}


def _request(content: str = "revenue by city", purpose: str = "router") -> LlmRequest:
    return LlmRequest(
        tier=LlmTier.SMALL,
        purpose=purpose,
        messages=(LlmMessage(role="user", content=content),),
        max_tokens=64,
    )


def test_key_is_stable_and_sensitive_to_request_adapter_and_model() -> None:
    keys = CassetteKeys(ADAPTERS, MODELS)
    base = keys.key(_request())
    assert keys.key(_request()) == base
    assert keys.key(_request("revenue by store")) != base
    assert CassetteKeys(ADAPTERS, MODELS | {LlmTier.SMALL: "small-b"}).key(_request()) != base
    assert CassetteKeys(ADAPTERS | {LlmTier.SMALL: "other"}, MODELS).key(_request()) != base
    # the other tier's model does not affect this tier's key
    assert CassetteKeys(ADAPTERS, MODELS | {LlmTier.FRONTIER: "big-b"}).key(_request()) == base


async def test_record_then_replay_hit(tmp_path: Path) -> None:
    store, keys = CassetteStore(tmp_path), CassetteKeys(ADAPTERS, MODELS)
    live = FakeLlmClient({"router": "lane L1"})
    recorded = await RecordingLlmClient(live, store, keys).complete(_request())

    replayed = await ReplayLlmClient(store, keys).complete(_request())
    assert replayed == recorded
    assert len(live.calls) == 1  # replay never called the live client


async def test_replay_miss_names_purpose_and_make_record(tmp_path: Path) -> None:
    replay = ReplayLlmClient(CassetteStore(tmp_path), CassetteKeys(ADAPTERS, MODELS))
    with pytest.raises(ReplayMissError, match=r"'router'.*make record"):
        await replay.complete(_request())


async def test_changed_model_misses_old_recording(tmp_path: Path) -> None:
    store = CassetteStore(tmp_path)
    await RecordingLlmClient(
        FakeLlmClient({"router": "x"}), store, CassetteKeys(ADAPTERS, MODELS)
    ).complete(_request())
    upgraded = CassetteKeys(ADAPTERS, MODELS | {LlmTier.SMALL: "small-b"})
    with pytest.raises(ReplayMissError):
        await ReplayLlmClient(store, upgraded).complete(_request())


async def test_recording_file_is_readable_json(tmp_path: Path) -> None:
    store, keys = CassetteStore(tmp_path), CassetteKeys(ADAPTERS, MODELS)
    await RecordingLlmClient(FakeLlmClient({"ir generation!": "{}"}), store, keys).complete(
        _request(purpose="ir generation!")
    )
    (path,) = tmp_path.rglob("*.json")
    assert path.parent.name == "ir_generation"
    assert path.name == f"{keys.key(_request(purpose='ir generation!'))}.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    assert (body["format"], body["adapter"], body["model"]) == (1, "anthropic", "small-a")
    assert body["request"]["purpose"] == "ir generation!"
    assert path.read_text(encoding="utf-8").endswith("}\n")
