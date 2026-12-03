"""EnrichmentStage inside ingestion runs, with a scripted LLM: batching, the hash gate (no
call when nothing changed), failures retried next run, rule groups never overridden, and
people's descriptions kept."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from harness.core import (
    ArtifactDraft,
    ArtifactStatus,
    CatalogSource,
    FakeClock,
    FakeLlmClient,
    FakeTable,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
    LlmRequest,
    LlmUnavailableError,
    RunStatus,
)
from harness.knowledge import ColumnGroupStage, EnrichmentStage, IngestionService, ProfileStage
from harness.knowledge.enrichment import PURPOSE, RESPONSE_SCHEMA, UPDATED_BY
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def answer(request: LlmRequest, *, group: str = "status") -> str:
    """Describes everything it is given; proposes ``group`` for ungrouped columns."""
    asked = json.loads(request.messages[0].content)
    return json.dumps(
        {
            "objects": [
                {
                    "object": o["object"],
                    "description": f"Rows of {o['object']}." if o["describe_object"] else "",
                    "columns": [
                        {
                            "column": c["name"],
                            "description": f"The {c['name']}.",
                            "group": group if c["needs_group"] else "none",
                        }
                        for c in o["columns"]
                    ],
                }
                for o in asked["objects"]
            ]
        }
    )


def tables() -> list[FakeTable]:
    return [
        FakeTable(
            name="orders",
            columns=(
                ("order_id", "INTEGER"),
                ("factor", "REAL"),  # a number with no telling name: the LLM decides
                ("gross_amount", "NUMERIC(12,2)"),
                ("note", "TEXT"),
            ),
            rows=tuple((i, (0.5, 1.5)[i % 2], 10.5 * i, f"n{i}") for i in range(1, 31)),
            primary_key=("order_id",),
        ),
        FakeTable(
            name="stores",
            columns=(("store_id", "INTEGER"), ("name", "TEXT")),
            rows=((1, "Pune"), (2, "Mumbai")),
            primary_key=("store_id",),
        ),
    ]


class Lab:
    def __init__(
        self, responder: Callable[[LlmRequest], str] = answer, *, batch_columns: int = 60
    ) -> None:
        self.tables = tables()
        self.catalog = InMemoryCatalogStore()
        self.clock = FakeClock(NOW)
        self.responder = responder
        self.llm = FakeLlmClient({PURPOSE: lambda r: self.responder(r)})
        self.service = IngestionService(
            {"s": source_settings()},
            self.catalog,
            lambda sid, _: InMemorySourceAdapter(sid, self.tables, clock=self.clock),
            self.clock,
            stages=[
                ProfileStage(100),
                ColumnGroupStage(status_max_distinct=50, min_confidence=0.5),
            ],
            source_stages=[
                EnrichmentStage(
                    self.llm, batch_columns=batch_columns, sample_values=3, max_tokens=4000
                )
            ],
            stale_after_s=60,
        )

    async def start(self) -> Lab:
        await self.catalog.upsert_source(
            CatalogSource(
                source_id="s", engine="memory", display_name="S", created_at=NOW, updated_at=NOW
            )
        )
        return self

    async def texts(self) -> dict[str, str]:
        return {
            a.subject: str(a.payload["text"])
            for a in await self.catalog.list_artifacts("s", kind="description")
            if a.status is not ArtifactStatus.HIDDEN
        }

    async def groups(self) -> dict[str, tuple[str, str]]:
        return {
            a.subject: (str(a.payload["group"]), a.updated_by)
            for a in await self.catalog.list_artifacts("s", kind="column_group")
            if a.status is not ArtifactStatus.HIDDEN
        }

    async def run(self, *, force: bool = False) -> dict[str, object]:
        self.clock.advance(timedelta(minutes=1))
        summary = await self.service.run("s", force=force)
        assert summary.run.status is RunStatus.SUCCEEDED
        return dict(summary.run.stats)


@pytest.fixture
async def lab() -> Lab:
    return await Lab().start()


async def test_one_batched_call_describes_everything(lab: Lab) -> None:
    stats = await lab.run()
    assert stats["llm_calls"] == 1  # 6 columns fit one batch
    assert stats["enriched"] == 2
    assert await lab.texts() == {
        "main.orders": "Rows of main.orders.",
        "main.orders.order_id": "The order_id.",
        "main.orders.factor": "The factor.",
        "main.orders.gross_amount": "The gross_amount.",
        "main.orders.note": "The note.",
        "main.stores": "Rows of main.stores.",
        "main.stores.store_id": "The store_id.",
        "main.stores.name": "The name.",
    }
    (request,) = lab.llm.calls
    assert request.response_schema == RESPONSE_SCHEMA
    assert request.tier.value == "small"
    sent = json.loads(request.messages[0].content)
    factor = next(c for c in sent["objects"][0]["columns"] if c["name"] == "factor")
    assert factor["needs_group"] is True
    assert sorted(factor["examples"]) == ["0.5", "1.5"]
    note = next(c for c in sent["objects"][0]["columns"] if c["name"] == "note")
    assert (note["group"], note["needs_group"]) == ("text", False)  # the rules placed it
    order_id = sent["objects"][0]["columns"][0]
    assert (order_id["group"], order_id["needs_group"]) == ("id", False)


async def test_leftover_groups_come_from_the_llm_and_rules_win(lab: Lab) -> None:
    await lab.run()
    groups = await lab.groups()
    assert groups["main.orders.factor"] == ("status", UPDATED_BY)  # whatever the LLM chose
    assert groups["main.orders.note"] == ("text", "rules:column_groups")
    assert groups["main.stores.name"] == ("attribute", "rules:column_groups")
    assert groups["main.orders.order_id"] == ("id", "rules:column_groups")
    assert groups["main.orders.gross_amount"] == ("money", "rules:column_groups")


async def test_no_call_when_the_hash_is_unchanged(lab: Lab) -> None:
    await lab.run()
    assert (await lab.run())["llm_calls"] == 0
    forced = await lab.run(force=True)  # data refreshed, definitions the same
    assert forced["llm_calls"] == 0
    assert forced["enrich_skipped"] == 2
    assert len(lab.llm.calls) == 1


async def test_a_changed_object_is_the_only_one_re_enriched(lab: Lab) -> None:
    await lab.run()
    stores = lab.tables[1]
    lab.tables[1] = FakeTable(
        name="stores",
        columns=(*stores.columns, ("city", "TEXT")),
        rows=tuple((*r, "x") for r in stores.rows),
        primary_key=stores.primary_key,
    )
    stats = await lab.run()
    assert (stats["llm_calls"], stats["enriched"], stats["enrich_skipped"]) == (1, 1, 1)
    sent = json.loads(lab.llm.calls[-1].messages[0].content)
    assert [o["object"] for o in sent["objects"]] == ["main.stores"]
    assert (await lab.texts())["main.stores.city"] == "The city."


async def test_large_objects_are_split_and_small_ones_packed() -> None:
    lab = await Lab(batch_columns=3).start()
    stats = await lab.run()
    # orders (4 columns) -> units of 3 and 1; stores (2) packs with the 1
    assert stats["llm_calls"] == 2
    first, second = (json.loads(c.messages[0].content)["objects"] for c in lab.llm.calls)
    assert [(o["object"], o["describe_object"], len(o["columns"])) for o in first] == [
        ("main.orders", True, 3)
    ]
    assert [(o["object"], o["describe_object"], len(o["columns"])) for o in second] == [
        ("main.orders", False, 1),
        ("main.stores", True, 2),
    ]
    assert len(await lab.texts()) == 8


async def test_failures_save_nothing_and_are_retried_next_run(lab: Lab) -> None:
    def down(request: LlmRequest) -> str:
        raise LlmUnavailableError("overloaded")

    lab.responder = down
    stats = await lab.run()
    assert (stats["enrich_failed"], stats.get("llm_calls", 0)) == (2, 0)
    assert await lab.texts() == {}

    lab.responder = lambda r: "not json"
    assert (await lab.run())["enrich_failed"] == 2

    lab.responder = answer
    stats = await lab.run()  # nothing changed in the schema, but nothing was recorded yet
    assert (stats["llm_calls"], stats["enriched"]) == (1, 2)


async def test_a_truncated_answer_is_a_failure(lab: Lab) -> None:
    lab.responder = lambda r: answer(r) + " " + "pad " * 5000  # beyond max_tokens
    assert (await lab.run())["enrich_failed"] == 2


async def test_people_keep_their_descriptions(lab: Lab) -> None:
    await lab.run()
    current = await lab.catalog.find_artifact("s", "description", "main.orders.note")
    assert current is not None
    await lab.catalog.save_artifact(
        ArtifactDraft(
            source_id="s",
            kind="description",
            subject="main.orders.note",
            payload={"object": "main.orders", "column": "note", "text": "Free-text delivery note."},
            status=ArtifactStatus.APPROVED,
            confidence=1.0,
            updated_by="steward",
        ),
        [],
        NOW,
    )
    orders = lab.tables[0]
    lab.tables[0] = FakeTable(
        name="orders",
        columns=(*orders.columns, ("coupon", "TEXT")),
        rows=tuple((*r, None) for r in orders.rows),
        primary_key=orders.primary_key,
        nullable=frozenset({"coupon"}),
    )
    stats = await lab.run()
    assert stats["llm_calls"] == 1
    assert (await lab.texts())["main.orders.note"] == "Free-text delivery note."
    assert (await lab.run())["llm_calls"] == 0  # the object's hash was still recorded


async def test_dropped_columns_and_objects_are_hidden(lab: Lab) -> None:
    await lab.run()
    lab.tables = [lab.tables[0]]
    orders = lab.tables[0]
    lab.tables[0] = FakeTable(
        name="orders",
        columns=orders.columns[:3],
        rows=tuple(r[:3] for r in orders.rows),
        primary_key=orders.primary_key,
    )
    stats = await lab.run()
    texts = await lab.texts()
    assert not {"main.stores", "main.stores.name", "main.orders.note"} & texts.keys()
    # descriptions: stores, its 2 columns, orders.note (their groups came from the rules,
    # so the grouping stage hides those)
    assert stats["enrich_hidden"] == 4
    assert "main.orders.note" not in await lab.groups()


async def test_a_withdrawn_rule_group_does_not_block_the_llm(lab: Lab) -> None:
    """The rules once claimed a column, then stopped (a better reading of its name): the
    claim is hidden as stale, and the LLM may group the column again."""
    await lab.run()
    current = await lab.catalog.find_artifact("s", "column_group", "main.orders.factor")
    assert current is not None
    history = await lab.catalog.artifact_history(current.artifact_id)
    await lab.catalog.save_artifact(  # the rules' claim, already withdrawn
        ArtifactDraft(
            source_id="s",
            kind="column_group",
            subject="main.orders.factor",
            payload={**current.payload, "group": "attribute", "stale": True},
            status=ArtifactStatus.HIDDEN,
            confidence=0.65,
            updated_by="rules:column_groups",
        ),
        history[-1].evidence,
        NOW,
    )
    # nothing else changed: the inputs hash as before, but the withdrawn claim re-opens it
    stats = await lab.run()
    assert stats["llm_calls"] == 1
    assert (await lab.groups())["main.orders.factor"] == ("status", UPDATED_BY)
    assert (await lab.run())["llm_calls"] == 0  # and only once
