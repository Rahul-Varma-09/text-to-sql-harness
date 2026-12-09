"""The enrichment lab (P2): fake tables, a scripted LLM answer and an ingestion service with the
enrichment stage. Shared by the enrichment tests and the security suite."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from harness.core import (
    ArtifactStatus,
    CatalogSource,
    FakeClock,
    FakeLlmClient,
    FakeTable,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
    LlmRequest,
    RunStatus,
)
from harness.knowledge import (
    ENRICHMENT_PURPOSE,
    ColumnGroupStage,
    EnrichmentStage,
    IngestionService,
    ProfileStage,
)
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
        self.llm = FakeLlmClient({ENRICHMENT_PURPOSE: lambda r: self.responder(r)})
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
