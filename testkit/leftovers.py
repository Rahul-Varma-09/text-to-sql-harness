"""Ingestion leftovers for tests (P9.7): artifacts on the seed's tables as scoring would leave
them, provisional, in review, hidden, stale, settled, so the Metadata Steward and the
``catalog.leftovers`` tool have something to work through."""

from datetime import UTC, datetime
from typing import Final

from pydantic import JsonValue

from harness.core import (
    ArtifactDraft,
    ArtifactStatus,
    CatalogSource,
    CatalogStore,
    EvidenceItem,
)

SOURCE: Final = "dw_ch"
NOW: Final = datetime(2026, 12, 1, tzinfo=UTC)
PHONE: Final = "9364804034"
"""A data value: shown only to people cleared to see column values."""

CODE_GROUP: Final = "silver.sz_fc_master.fc_name"
TRIP_JOIN: Final = "silver.sz_trip.da_employee_id->silver.sz_employee.employee_id"
FC_DESCRIPTION: Final = "silver.sz_fc_master"
CONTACT_NUMBER: Final = "silver.sz_fcmaster.iswithdadevicecontactno"
STALE_GROUP: Final = "silver.sz_shipment_temp.app_status_code"
SETTLED_GROUP: Final = "silver.sz_transporter.city"

LEFTOVER_SUBJECTS: Final = (TRIP_JOIN, CODE_GROUP, CONTACT_NUMBER, FC_DESCRIPTION)
"""The leftovers, highest priority (impact x uncertainty) first."""


def _ev(kind: str, score: float, detail: str) -> EvidenceItem:
    return EvidenceItem(kind=kind, score=score, details={"detail": detail}, observed_at=NOW)


Row = tuple[str, str, dict[str, JsonValue], ArtifactStatus, float, float, list[EvidenceItem]]
_ARTIFACTS: Final[tuple[Row, ...]] = (
    (
        "relationship",
        TRIP_JOIN,
        {
            "from": {"object": "silver.sz_trip", "column": "da_employee_id"},
            "to": {"object": "silver.sz_employee", "column": "employee_id"},
            "join": "silver.sz_trip.da_employee_id = silver.sz_employee.employee_id",
            "cardinality": "many_to_one",
        },
        ArtifactStatus.PROVISIONAL,
        0.75,
        37.0,
        [
            _ev("name_match", 0.6, "da_employee_id ends with sz_employee's key employee_id"),
            _ev("value_overlap", 1.0, "56 of 56 sampled distinct values are in the parent"),
        ],
    ),
    (
        "column_group",
        CODE_GROUP,
        {
            "object": "silver.sz_fc_master",
            "column": "fc_name",
            "group": "id",
            "native_type": "String",
            "type_family": "string",
        },
        ArtifactStatus.PROVISIONAL,
        0.6,
        1.0,
        [_ev("id_type", 0.6, "String column named like a key")],
    ),
    (
        "numeric_text",
        CONTACT_NUMBER,
        {
            "object": "silver.sz_fcmaster",
            "column": "iswithdadevicecontactno",
            "examples": [PHONE, "9288921294"],
            "native_type": "String",
            "suggested_type": "integer",
        },
        ArtifactStatus.REVIEW,
        0.9,
        1.0,
        [_ev("numeric_values", 0.9, f"all 20 sampled values are numbers, e.g. {PHONE}, 92889")],
    ),
    (
        "description",
        FC_DESCRIPTION,
        {"object": "silver.sz_fc_master", "text": "Fulfilment centres.", "input_hash": "abc"},
        ArtifactStatus.HIDDEN,
        0.95,
        1.0,
        [EvidenceItem(kind="llm", score=0.95, details={"model": "small"}, observed_at=NOW)],
    ),
    (
        "column_group",
        STALE_GROUP,
        {
            "object": "silver.sz_shipment_temp",
            "column": "app_status_code",
            "group": "status",
            "stale": True,
        },
        ArtifactStatus.HIDDEN,
        0.1,
        1.0,
        [],
    ),
    (
        "column_group",
        SETTLED_GROUP,
        {"object": "silver.sz_transporter", "column": "city", "group": "attribute"},
        ArtifactStatus.APPROVED,
        0.2,
        1.0,
        [],
    ),
)


async def seed_leftovers(catalog: CatalogStore) -> dict[str, str]:
    """Write the leftovers (and one stale, one settled artifact) to ``catalog`` under source
    ``dw_ch``; returns each subject's artifact id."""
    if await catalog.get_source(SOURCE) is None:
        await catalog.upsert_source(
            CatalogSource(
                source_id=SOURCE,
                engine="clickhouse",
                display_name=SOURCE,
                created_at=NOW,
                updated_at=NOW,
            )
        )
    ids = {}
    for kind, subject, payload, status, confidence, impact, evidence in _ARTIFACTS:
        saved = await catalog.save_artifact(
            ArtifactDraft(
                source_id=SOURCE,
                kind=kind,
                subject=subject,
                payload=payload,
                status=status,
                confidence=confidence,
                impact=impact,
                updated_by="rules:test",
                reason=f"tier: {status.value}",
            ),
            evidence,
            NOW,
        )
        ids[subject] = saved.artifact_id
    return ids
