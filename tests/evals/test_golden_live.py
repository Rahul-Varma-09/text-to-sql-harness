"""T5 (P3.12): the golden set's quick sample (EVAL_SAMPLE cases) on the live model, against the
stack's ClickHouse and Cube, capped by EVAL_MAX_COST. Costs money; skipped unless LLM_API_KEY
is set. Writes its report to EVAL_REPORT_DIR. `make eval` runs the whole set the same way.

Asserts that the run completes and is scored, not a level of accuracy: the gate records the
numbers (against Architecture 1's baseline) rather than requiring them."""

from pathlib import Path

import pytest

from app.evals import run_eval
from harness.config import load_settings, recording_environ
from harness.core import InMemoryStores, InMemoryVectorStore
from harness.evals import load_golden_set
from testkit.cube import seed_catalog

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[2]


async def test_the_golden_sample_on_the_live_model() -> None:
    base = load_settings(REPO_ROOT / ".env.integration", environ=recording_environ())
    if base.llm.api_key is None:
        pytest.skip("LLM_API_KEY not set; the live golden sample is skipped")
    settings = base.model_copy(
        update={"stores": base.stores.model_copy(update={"meta_db_adapter": "memory"})}
    )
    stores = InMemoryStores()
    await seed_catalog(settings, catalog=stores.catalog)
    golden = load_golden_set(REPO_ROOT / settings.evals.golden_set).sample(settings.evals.sample)
    outcome = await run_eval(
        settings,
        golden,
        "live",
        report_dir=REPO_ROOT / settings.evals.report_dir,
        stores=stores,
        vectors=InMemoryVectorStore(),
    )
    print(outcome.report_md.read_text(encoding="utf-8"))
    crashed = [c.id for c in outcome.run.cases if c.reason.startswith("crashed")]
    assert not crashed
    assert outcome.summary.ran + outcome.summary.skipped == len(golden.cases)
    assert outcome.summary.cost_total <= settings.evals.max_cost + outcome.run.cases[-1].cost
