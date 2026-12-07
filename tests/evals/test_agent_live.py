"""T5 (P9.8): the agents' quick sample (EVAL_AGENT_SAMPLE cases, every agent at least once) on
the live model, against the stack's ClickHouse and Cube, capped by EVAL_MAX_COST. Costs money;
skipped unless LLM_API_KEY is set. Writes its report to EVAL_REPORT_DIR; `make agent-eval` runs
the same sample, `make agent-eval-record` the whole set, saving recordings for replay.

What a live model must always do, whatever it chooses: no run over its step or token budget,
no answer from the Growth Advisor or the Metadata Steward that fails its check (a suggestion
without a test design never comes back), no change to the catalog. How many cases pass is
recorded, not required: the trajectory checks are judgement the report tracks over time."""

from pathlib import Path

import pytest

from app.agent_evals import run_agent_eval
from harness.config import load_settings, recording_environ
from harness.core import InMemoryStores, InMemoryVectorStore
from harness.evals import load_agent_set
from testkit.cube import seed_catalog
from testkit.leftovers import seed_leftovers
from testkit.narration import PEER

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[2]


async def test_the_agents_sample_on_the_live_model(tmp_path: Path) -> None:
    base = load_settings(REPO_ROOT / ".env.integration", environ=recording_environ())
    if base.llm.api_key is None:
        pytest.skip("LLM_API_KEY not set; the live agent sample is skipped")
    settings = base.model_copy(
        update={"stores": base.stores.model_copy(update={"meta_db_adapter": "memory"})}
    )
    stores = InMemoryStores()
    await seed_catalog(settings, catalog=stores.catalog)
    await seed_leftovers(stores.catalog)
    await stores.findings.record(PEER)
    cases = load_agent_set(REPO_ROOT / settings.evals.agent_set).sample(settings.evals.agent_sample)
    outcome = await run_agent_eval(
        settings,
        cases,
        "live",
        report_dir=REPO_ROOT / settings.evals.report_dir,
        recordings=tmp_path,  # live mode records nothing; never the committed recordings
        stores=stores,
        vectors=InMemoryVectorStore(),
    )
    print(outcome.report_md.read_text(encoding="utf-8"))
    run, summary = outcome.run, outcome.summary
    assert not [c.id for c in run.cases if c.reason.startswith("status: failed: crashed")]
    assert summary.ran + summary.skipped == len(cases.cases)
    assert summary.over_budget == ()
    holds = summary.by_check.get("answer_holds")
    assert holds is None or holds.correct == holds.total
    nothing = summary.by_check.get("changes_nothing")
    assert nothing is None or nothing.correct == nothing.total
