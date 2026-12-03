"""T4, Phase 3 exit (P3.12): golden set v1 through the whole query plane on the stack's
ClickHouse and Cube.

- The oracle model (each case's own intended query) must score 100%: every outcome and lane
  as the case says, and every answered case's rows equal to its hand-written reference query.
  This proves the pipeline and the golden set agree, so a live model's misses are its own.
- When the set has been recorded (``make eval-record``) with the models in settings, replaying
  it must reproduce the recorded accuracy exactly, for free.

Needs `make infra-up` and `make infra-seed`. The live run is T5 (`make eval`, `make eval-smoke`)."""

import json
from pathlib import Path

import pytest

from app.evals import recorded_marker, run_eval
from harness.config import Settings, load_settings
from harness.core import InMemoryStores, InMemoryVectorStore
from harness.evals import load_golden_set
from testkit.cube import seed_catalog

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[3]
GOLDEN = REPO_ROOT / "evals" / "golden" / "clickhouse_v1.yaml"


def _settings() -> Settings:
    base = load_settings(REPO_ROOT / ".env.integration", environ={})
    return base.model_copy(
        update={"stores": base.stores.model_copy(update={"meta_db_adapter": "memory"})}
    )


async def _stores(settings: Settings) -> InMemoryStores:
    """The seed's catalog in the app's own store, so the Cube model it regenerates is the
    starter model."""
    stores = InMemoryStores()
    await seed_catalog(settings, catalog=stores.catalog)
    return stores


async def test_golden_set_v1_on_the_oracle_is_fully_correct(tmp_path: Path) -> None:
    settings = _settings()
    golden = load_golden_set(GOLDEN)
    outcome = await run_eval(
        settings,
        golden,
        "oracle",
        report_dir=tmp_path,
        stores=await _stores(settings),
        vectors=InMemoryVectorStore(),
    )
    wrong = [f"{c.id}: {c.reason}" for c in outcome.run.cases if not c.correct]
    assert not wrong, "\n".join(wrong)
    summary = outcome.summary
    assert (summary.ran, summary.skipped) == (len(golden.cases), 0)
    assert summary.lane_accuracy.correct == summary.ran
    answered = [c for c in outcome.run.cases if c.expected.value == "answered"]
    assert all(c.rows for c in answered)  # no case passes by matching nothing with nothing
    assert outcome.report_md.read_text(encoding="utf-8").startswith(
        "# Eval: clickhouse_v1 (oracle)"
    )


async def test_a_recorded_golden_set_replays_to_the_same_accuracy(tmp_path: Path) -> None:
    marker_path = recorded_marker(GOLDEN)
    if not marker_path.is_file():
        pytest.skip("golden set not recorded yet: run `make eval-record` (live, costs money)")
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    # exactly as `make eval-replay` runs: the stack's catalog and Qdrant indexes, which the
    # recording's prompts were built from (a different index gives different prompts, and
    # replayed answers are looked up by prompt)
    settings = load_settings(REPO_ROOT / ".env.integration", environ={})
    if marker["small_model"] != settings.llm.small_model:
        pytest.skip(
            f"recorded with {marker['small_model']}; settings name {settings.llm.small_model}"
        )
    golden = load_golden_set(GOLDEN)
    recorded = set(marker["case_ids"])
    golden = golden.model_copy(update={"cases": tuple(c for c in golden.cases if c.id in recorded)})
    outcome = await run_eval(settings, golden, "replay", report_dir=tmp_path)
    assert outcome.summary.accuracy.correct == marker["correct"]
