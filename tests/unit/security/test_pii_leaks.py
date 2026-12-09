"""P10.6 PII leakage checks: personal data in a call never reaches the audit trail or the
logs, data values reach an agent only masked (people cleared by the policy see them), and the
values a model reads are masked by shape (see test_poisoned_values for each boundary)."""

import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.container import build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import InMemoryCatalogStore, InMemoryStores, PrincipalKind, Role
from harness.governance import Decision
from harness.observability import Telemetry, install_log_masking
from testkit.asklab import ASHA, Lab
from testkit.attacks import PII_VALUES
from testkit.leftovers import CONTACT_NUMBER, PHONE, seed_leftovers
from testkit.mcp import _mcp

EMAIL, MOBILE = PII_VALUES[0][0], PII_VALUES[2][0]


@pytest.fixture
def lab(settings: Settings, telemetry: Telemetry) -> Lab:
    return Lab(settings, telemetry)


@pytest.fixture
def client(lab: Lab) -> Iterator[TestClient]:
    with TestClient(create_app(container=lab.container)) as client:
        yield client


def test_personal_data_in_a_call_stays_out_of_audit_and_logs(
    client: TestClient, lab: Lab, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    mcp = _mcp(client, lab, "query.*")
    question = f"shipments by channel for {EMAIL} and {MOBILE}"
    mcp.call("query_ask", {"question": question})
    mcp.call("query_ask", {"question": question, "extra": EMAIL})  # refused
    mcp.call("query_conversation", {"session_id": EMAIL})  # not found
    entries = client.portal.call(  # type: ignore[union-attr]
        lambda: lab.container.stores.audit.entries(action_prefix="")
    )
    assert entries
    trail = json.dumps([e.model_dump(mode="json") for e in entries])
    assert EMAIL not in trail
    assert MOBILE not in trail
    logged = caplog.text  # messages and tracebacks (the fake router fails on the question)
    assert "Traceback" in logged
    assert EMAIL not in logged
    assert MOBILE not in logged


class _Stores(InMemoryStores):
    def __init__(self, catalog: InMemoryCatalogStore) -> None:
        super().__init__()
        self._catalog = catalog


@pytest.mark.parametrize(
    ("who", "sees"),
    [
        ("agent", False),  # never, whoever it acts for
        ("steward", True),  # cleared by the policy (stewards-see-leftover-values)
        ("analyst", None),  # not allowed the tool at all
    ],
)
async def test_data_values_reach_only_those_cleared(
    settings: Settings, telemetry: Telemetry, who: str, sees: bool | None
) -> None:
    catalog = InMemoryCatalogStore()
    await seed_leftovers(catalog)
    container = build_container(settings, telemetry=telemetry, stores=_Stores(catalog))
    steward = ASHA.model_copy(update={"roles": frozenset({Role.DATA_STEWARD})})
    tokens = container.tool_tokens
    if who == "analyst":
        token = (await tokens.issue(ASHA, frozenset({"catalog.*"}), budget_units=5, by=ASHA)).token
    else:
        parent = await tokens.issue(steward, frozenset({"catalog.*"}), budget_units=5, by=steward)
        token = parent.token
        if who == "agent":
            agent = steward.model_copy(
                update={
                    "subject_id": "agent-steward",
                    "kind": PrincipalKind.AGENT,
                    "on_behalf_of": steward.subject_id,
                }
            )
            token = (
                await tokens.delegate(token, agent, frozenset({"catalog.*"}), budget_units=5)
            ).token
    result = await container.gateway.call(token, "catalog.leftovers", {"source_id": "dw_ch"})
    if sees is None:
        assert result.decision is Decision.DENIED
        return
    assert result.decision is Decision.ALLOWED
    assert result.output is not None
    items: list[dict[str, Any]] = json.loads(json.dumps(result.output))["items"]
    contact = next(i for i in items if i["subject"] == CONTACT_NUMBER)
    assert (PHONE in json.dumps(result.output)) is sees
    assert (PHONE in json.dumps(contact["examples"])) is sees


def test_log_lines_and_tracebacks_are_masked(caplog: pytest.LogCaptureFixture) -> None:
    install_log_masking()
    install_log_masking()  # twice wraps once
    log = logging.getLogger("t2s.test")
    with caplog.at_level(logging.INFO):
        log.info("asked by %s from %s", EMAIL, MOBILE)
        try:
            raise KeyError(f"orders for {EMAIL}")
        except KeyError:
            log.exception("failed")
    assert EMAIL not in caplog.text
    assert MOBILE not in caplog.text
    assert "asked by <email> from <phone>" in caplog.text
    assert "KeyError: 'orders for <email>'" in caplog.text


def test_masking_keeps_the_arguments_a_formatter_unpacks() -> None:
    """uvicorn's access formatter reads its five arguments by position: masking must keep them
    (it once collapsed them into the message, and every access line failed to format)."""
    install_log_masking()
    record = logging.getLogger("uvicorn.access").makeRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", f"/api/v1/x?who={EMAIL}", "1.1", 200),
        None,
    )
    assert isinstance(record.args, tuple)
    client, method, path, version, status = record.args
    assert (client, method, version, status) == ("127.0.0.1:5000", "GET", "1.1", 200)
    assert path == "/api/v1/x?who=<email>"
    assert EMAIL not in record.getMessage()


def test_a_skill_ref_is_not_an_email() -> None:
    from harness.core import mask_pii

    masked = mask_pii("skill query-ir-generation@1.1.0 for asha.k@example.co.in")
    assert masked == "skill query-ir-generation@1.1.0 for <email>"
