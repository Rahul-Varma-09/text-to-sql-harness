"""Findings to narrate (P7.8), shaped like the seed warehouse's real ones: Hyderabad behind
its peers on revenue per order (money, held by Laya for a small sample) and a billing rule
broken in Jaipur. Shared by the narrator's unit tests and its replay test."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final

from harness.core import (
    AbsoluteRange,
    Evidence,
    EvidenceCheck,
    Filter,
    FilterOp,
    Finding,
    FindingCategory,
    FindingKind,
    Impact,
    Measure,
    MeasureKind,
    QueryIR,
    TimeWindow,
    Validation,
    Verdict,
    VerdictDecision,
)

NOW: Final = datetime(2026, 12, 5, 10, tzinfo=UTC)
WINDOW: Final = AbsoluteRange(start=date(2026, 9, 6), end=date(2026, 12, 4))


def _checked(observed: float) -> Validation:
    return Validation(
        status="verified",
        checks=(EvidenceCheck(index=0, status="verified", observed=observed, recomputed=observed),),
        checked_at=NOW,
        tolerance=0.001,
    )


def _held(*reasons: str) -> Verdict:
    return Verdict(
        decision=VerdictDecision.HOLD,
        rule_ids=("small-sample", "laya:money"),
        reasons=reasons,
        decided_at=NOW,
        version="v1@test",
    )


PEER: Final = Finding(
    kind=FindingKind.GROWTH_OPPORTUNITY,
    category=FindingCategory.GROWTH,
    domain="sales",
    title="Hyderabad lags its peers on revenue per order",
    summary=(
        "Hyderabad's revenue per order was 9,623 (order count 6), against 28,244 for the top "
        "25% of city peers (median 25,968). Matching them is worth 111,723 revenue over "
        "2026-09-06 to 2026-12-04."
    ),
    metrics=("orders.revenue", "orders.order_count"),
    segment={"customers.city": "Hyderabad"},
    evidence=(
        Evidence(
            ir=QueryIR(
                metrics=("orders.revenue", "orders.order_count"),
                filters=(
                    Filter(member="customers.city", op=FilterOp.EQUALS, values=("Hyderabad",)),
                ),
                time=TimeWindow(dimension="orders.order_date", period=WINDOW),
            ),
            measure=Measure(
                kind=MeasureKind.RATIO, metric="orders.revenue", per="orders.order_count"
            ),
            observed=9623.1,
            expected=28243.62,
            sample_size=6,
            as_of=NOW,
            result_hash="sha256:peer",
        ),
    ),
    impact=Impact(
        amount=Decimal("111723.12"),
        currency="INR",
        basis="Revenue if the city's orders in the window had matched the top quarter of cities.",
    ),
    confidence=0.84,
    detector="growth",
    detector_version="peer:city-order-value@v1@test",
    detected_at=NOW,
    key="city-order-value|Hyderabad",
    validation=_checked(9623.1),
    verdict=_held(
        "Money is at stake: a person approves it, never Laya alone.",
        "Only 6 records behind it; 30 are wanted before acting unseen.",
    ),
)

BILLING: Final = Finding(
    kind=FindingKind.INVARIANT_VIOLATION,
    category=FindingCategory.MISTAKE,
    domain="operations",
    title="Billed value below booked value (customer city Jaipur)",
    summary=(
        "customer city Jaipur: billed 10,497.96 against at least 13,215.4 expected "
        "(95% of booked) over 29 shipments."
    ),
    metrics=("shipments.billed_value", "shipments.booked_value"),
    segment={"shipments.customer_city": "Jaipur"},
    evidence=(
        Evidence(
            ir=QueryIR(
                metrics=(
                    "shipments.billed_value",
                    "shipments.booked_value",
                    "shipments.shipment_count",
                ),
                filters=(
                    Filter(
                        member="shipments.customer_city", op=FilterOp.EQUALS, values=("Jaipur",)
                    ),
                ),
                time=TimeWindow(
                    dimension="orders.order_date",
                    period=AbsoluteRange(start=date(2026, 11, 5), end=date(2026, 12, 4)),
                ),
            ),
            measure=Measure(kind=MeasureKind.VALUE, metric="shipments.billed_value"),
            observed=10497.96,
            expected=13215.4,
            sample_size=29,
            as_of=NOW,
            result_hash="sha256:billing",
        ),
    ),
    impact=Impact(
        amount=Decimal("2717.44"),
        currency="INR",
        basis="Booked value not billed: the shortfall against booked.",
    ),
    confidence=0.9,
    detector="invariant_rules",
    detector_version="billed-at-least-booked@v1@test",
    detected_at=NOW,
    key="billed-at-least-booked",
    validation=_checked(10497.96),
    verdict=_held(
        "Money is at stake: a person approves it, never Laya alone.",
        "Only 29 records behind it; 30 are wanted before acting unseen.",
    ),
)

CASES: Final = {"peer": PEER, "billing": BILLING}
