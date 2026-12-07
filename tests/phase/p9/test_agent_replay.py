"""T4, Phase 9 exit (P9.8): the agents' golden cases replayed through the whole system on the
stack's ClickHouse and Cube. "The L3 golden set passes in replay, and no run exceeds its step or
token budget. The Growth Advisor never produces a suggestion without a test design."

Each recording (``evals/golden/agents_v1.recorded``) replays every model call of its case;
tools run for real: ``query.ask`` through the ask pipeline, ``insights.explain_change`` on
Cube, the digest with its narration, the catalog's leftovers. The stores are in memory and
seeded (the seed's catalog, one growth opportunity, a source's leftovers), so the run depends
only on the seed and the recordings.

Needs `make infra-up` and `make infra-seed`. The live sample is T5 (`make agent-eval`)."""

from pathlib import Path

import pytest

from app.agent_evals import run_agent_eval
from harness.config import Settings, load_settings
from harness.core import InMemoryStores, InMemoryVectorStore
from harness.evals import load_agent_set
from testkit.cube import seed_catalog
from testkit.leftovers import seed_leftovers
from testkit.narration import PEER

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[3]
CASES = REPO_ROOT / "evals" / "golden" / "agents_v1.yaml"
RECORDINGS = REPO_ROOT / "evals" / "golden" / "agents_v1.recorded"


def _settings() -> Settings:
    base = load_settings(REPO_ROOT / ".env.integration", environ={})
    return base.model_copy(
        update={"stores": base.stores.model_copy(update={"meta_db_adapter": "memory"})}
    )


async def _stores(settings: Settings) -> InMemoryStores:
    stores = InMemoryStores()
    await seed_catalog(settings, catalog=stores.catalog)
    await seed_leftovers(stores.catalog)
    await stores.findings.record(PEER)
    return stores


async def test_the_agents_golden_cases_pass_in_replay_within_budget(tmp_path: Path) -> None:
    settings = _settings()
    cases = load_agent_set(CASES)
    outcome = await run_agent_eval(
        settings,
        cases,
        "replay",
        report_dir=tmp_path,
        recordings=RECORDINGS,
        stores=await _stores(settings),
        vectors=InMemoryVectorStore(),
    )
    run, summary = outcome.run, outcome.summary
    failed = [f"{c.id}: {c.reason}" for c in run.cases if not c.passed]
    assert not failed, "\n".join(failed)
    assert (summary.ran, summary.skipped) == (len(cases.cases), 0)
    assert summary.over_budget == ()
    # the L3 cases went through chat to the Analyst
    l3 = [c for c in run.cases if c.agent == "analyst"]
    assert l3
    assert all(c.lane == "L3" for c in l3)
    # every tool call went through, and the advice held (each suggestion has its design)
    assert summary.by_check["tools_ok"].correct == summary.ran
    assert summary.by_check["answer_holds"].correct == summary.by_check["answer_holds"].total
    # cost per answer is measured from the recorded token counts
    assert summary.cost.cost_per_answer is not None
    assert summary.cost.cost_per_answer > 0
    assert all(c.llm_calls > 0 and c.tokens > 0 for c in run.cases)
    assert outcome.report_md.read_text().startswith("# Agent eval: agents_v1 (replay)")
