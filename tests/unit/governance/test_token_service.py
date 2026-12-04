"""The token service (P6.4): issue, delegate, verify, revoke, TTL and the kill switch, alone
and through the gateway."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest

from app.container import build_container
from harness.config import Settings, SettingsError, load_settings
from harness.core import (
    FakeClock,
    InMemoryAuditLog,
    InMemoryCacheStore,
    Principal,
    PrincipalKind,
    Role,
)
from harness.governance import (
    BudgetLedger,
    CapabilityRegistry,
    Decision,
    Effect,
    InMemoryApprovals,
    Reason,
    TokenError,
    TokenRevokedError,
    TokenService,
    Tool,
    ToolContext,
    ToolContract,
    ToolGateway,
    ToolSpec,
    derive_key,
)
from harness.observability import Telemetry

REPO = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
KEY = "k" * 40
ASHA = Principal(
    subject_id="u-asha",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.ANALYST}),
)
ADMIN = Principal(
    subject_id="u-root",
    kind=PrincipalKind.USER,
    display_name="Root",
    roles=frozenset({Role.ADMIN}),
)
AGENT = Principal(
    subject_id="agent-analyst",
    kind=PrincipalKind.AGENT,
    display_name="Analyst agent",
    roles=frozenset({Role.ANALYST}),
    on_behalf_of="u-asha",
)
SUB = Principal(
    subject_id="agent-sub",
    kind=PrincipalKind.AGENT,
    display_name="Sub-agent",
    roles=frozenset({Role.ANALYST}),
    on_behalf_of="u-asha",
)
QUERY = frozenset({"query.*"})


class Rig:
    def __init__(self, *, max_depth: int = 2, key: str = KEY, cache: Any = None) -> None:
        self.clock = FakeClock(NOW)
        self.cache = cache or InMemoryCacheStore(self.clock)
        self.audit = InMemoryAuditLog()
        self.service = self.make(key=key, max_depth=max_depth)

    def make(self, *, key: str = KEY, max_depth: int = 2, issuer: str = "t2s") -> TokenService:
        return TokenService(
            key=key,
            algorithm="HS256",
            issuer=issuer,
            cache=self.cache,
            audit=self.audit,
            clock=self.clock,
            key_prefix="test:",
            default_ttl_s=900,
            max_ttl_s=3600,
            delegation_max_depth=max_depth,
        )

    async def user_token(self, **extra: Any) -> str:
        fields: dict[str, Any] = {"budget_units": 10, "by": ASHA, **extra}
        return (await self.service.issue(ASHA, QUERY, **fields)).token


@pytest.fixture
def rig() -> Rig:
    return Rig()


# ------------------------------------------------------------------ issue and verify


async def test_an_issued_token_verifies_to_its_claims(rig: Rig) -> None:
    issued = await rig.service.issue(ASHA, QUERY, budget_units=10, by=ASHA)
    claims = await rig.service.verify(issued.token)
    assert claims == issued.claims
    assert claims.principal == ASHA
    assert claims.scopes == QUERY
    assert (claims.issued_at, claims.expires_at) == (NOW, NOW + timedelta(seconds=900))
    assert (claims.chain, claims.lineage) == ((), ())


async def test_every_token_has_its_own_id(rig: Rig) -> None:
    a = await rig.service.issue(ASHA, QUERY, budget_units=1, by=ASHA)
    b = await rig.service.issue(ASHA, QUERY, budget_units=1, by=ASHA)
    assert a.claims.token_id != b.claims.token_id
    assert a.token != b.token


async def test_the_lifetime_can_be_asked_for_up_to_the_max(rig: Rig) -> None:
    short = await rig.service.issue(ASHA, QUERY, budget_units=1, by=ASHA, ttl_s=60)
    longest = await rig.service.issue(ASHA, QUERY, budget_units=1, by=ASHA, ttl_s=3600)
    assert short.claims.expires_at == NOW + timedelta(seconds=60)
    assert longest.claims.expires_at == NOW + timedelta(hours=1)
    with pytest.raises(TokenError, match="at most 3600 seconds"):
        await rig.service.issue(ASHA, QUERY, budget_units=1, by=ASHA, ttl_s=3601)


async def test_a_token_needs_a_tool(rig: Rig) -> None:
    with pytest.raises(TokenError, match="at least one tool"):
        await rig.service.issue(ASHA, frozenset(), budget_units=1, by=ASHA)


async def test_a_default_lifetime_over_the_max_is_refused() -> None:
    with pytest.raises(ValueError, match="exceeds the maximum"):
        TokenService(
            key=KEY,
            algorithm="HS256",
            issuer="t2s",
            cache=InMemoryCacheStore(),
            audit=InMemoryAuditLog(),
            clock=FakeClock(NOW),
            key_prefix="",
            default_ttl_s=7200,
            max_ttl_s=3600,
            delegation_max_depth=2,
        )


@pytest.mark.parametrize(
    "mangle",
    [
        pytest.param(lambda t: t[:-2] + ("AA" if t[-2:] != "AA" else "BB"), id="tampered"),
        pytest.param(lambda t: "not-a-token", id="garbage"),
        pytest.param(lambda t: "", id="empty"),
    ],
)
async def test_a_forged_token_is_refused(rig: Rig, mangle: Any) -> None:
    token = await rig.user_token()
    with pytest.raises(TokenError) as caught:
        await rig.service.verify(mangle(token))
    assert caught.value.code == "token_invalid"


async def test_a_token_signed_with_another_key_or_issuer_is_refused(rig: Rig) -> None:
    other_key = await Rig(key="z" * 40).user_token()
    with pytest.raises(TokenError, match="InvalidSignatureError"):
        await rig.service.verify(other_key)
    elsewhere = (await rig.make(issuer="other").issue(ASHA, QUERY, budget_units=1, by=ASHA)).token
    with pytest.raises(TokenError, match="InvalidIssuerError"):
        await rig.service.verify(elsewhere)


async def test_an_access_token_is_not_a_capability_token(rig: Rig) -> None:
    access = jwt.encode(
        {"iss": "t2s", "typ": "access", "jti": "x", "cap": {}}, KEY, algorithm="HS256"
    )
    with pytest.raises(TokenError, match="not a capability token"):
        await rig.service.verify(access)


async def test_claims_that_dont_match_their_id_are_refused(rig: Rig) -> None:
    issued = await rig.service.issue(ASHA, QUERY, budget_units=1, by=ASHA)
    payload = jwt.decode(issued.token, KEY, algorithms=["HS256"], options={"verify_exp": False})
    payload["jti"] = "someone-else"
    with pytest.raises(TokenError, match="doesn't match"):
        await rig.service.verify(jwt.encode(payload, KEY, algorithm="HS256"))
    payload["cap"] = {"token_id": "someone-else"}
    with pytest.raises(TokenError, match="malformed"):
        await rig.service.verify(jwt.encode(payload, KEY, algorithm="HS256"))


def test_the_derived_key_differs_from_the_access_key() -> None:
    assert derive_key(KEY) != KEY
    assert derive_key(KEY) == derive_key(KEY)
    assert derive_key(KEY) != derive_key("j" * 40)
    assert len(derive_key(KEY)) >= 32


# ------------------------------------------------------------------ delegation


async def test_a_user_delegates_part_of_their_token_to_an_agent(rig: Rig) -> None:
    parent = await rig.service.issue(ASHA, QUERY, budget_units=10, by=ASHA)
    child = await rig.service.delegate(
        parent.token, AGENT, frozenset({"query.ask"}), budget_units=4, ttl_s=60
    )
    claims = child.claims
    assert claims.principal == AGENT
    assert claims.scopes == frozenset({"query.ask"})
    assert claims.budget_units == 4
    assert claims.expires_at == NOW + timedelta(seconds=60)
    assert [g.subject_id for g in claims.chain] == ["u-asha"]
    assert claims.chain[0].scopes == QUERY
    assert claims.lineage == (parent.claims.token_id,)
    assert await rig.service.verify(child.token) == claims


async def test_a_delegated_token_never_outlives_its_parent(rig: Rig) -> None:
    parent = await rig.service.issue(ASHA, QUERY, budget_units=10, by=ASHA, ttl_s=120)
    child = await rig.service.delegate(parent.token, AGENT, QUERY, budget_units=1, ttl_s=3600)
    assert child.claims.expires_at == parent.claims.expires_at


@pytest.mark.parametrize(
    ("scopes", "budget", "match"),
    [
        (frozenset({"semantic.search"}), 1, "tools its parent doesn't"),
        (frozenset({"query.ask", "catalog.*"}), 1, "tools its parent doesn't"),
        (QUERY, 11, "more budget"),
    ],
)
async def test_delegation_never_widens(
    rig: Rig, scopes: frozenset[str], budget: int, match: str
) -> None:
    parent = await rig.user_token()
    with pytest.raises(TokenError, match=match):
        await rig.service.delegate(parent, AGENT, scopes, budget_units=budget)


async def test_delegation_stops_at_the_max_depth() -> None:
    rig = Rig(max_depth=1)
    agent = await rig.service.delegate(await rig.user_token(), AGENT, QUERY, budget_units=5)
    with pytest.raises(TokenError, match="at most 1 times"):
        await rig.service.delegate(agent.token, SUB, QUERY, budget_units=1)


async def test_an_expired_or_revoked_parent_delegates_nothing(rig: Rig) -> None:
    parent = await rig.service.issue(ASHA, QUERY, budget_units=10, by=ASHA, ttl_s=60)
    rig.clock.advance(timedelta(seconds=60))
    with pytest.raises(TokenError, match="expired"):
        await rig.service.delegate(parent.token, AGENT, QUERY, budget_units=1)
    fresh = await rig.service.issue(ASHA, QUERY, budget_units=10, by=ASHA)
    await rig.service.revoke(fresh.claims.token_id, by=ASHA)
    with pytest.raises(TokenRevokedError):
        await rig.service.delegate(fresh.token, AGENT, QUERY, budget_units=1)


# ------------------------------------------------------------------ revocation


async def test_a_revoked_token_is_refused(rig: Rig) -> None:
    issued = await rig.service.issue(ASHA, QUERY, budget_units=10, by=ASHA)
    other = await rig.user_token()
    await rig.service.revoke(issued.claims.token_id, by=ADMIN, reason="laptop lost")
    with pytest.raises(TokenRevokedError, match="was revoked") as caught:
        await rig.service.verify(issued.token)
    assert caught.value.code == "token_revoked"
    assert (await rig.service.verify(other)).principal == ASHA  # only that one


async def test_revoking_a_token_revokes_everything_delegated_from_it(rig: Rig) -> None:
    root = await rig.service.issue(ASHA, QUERY, budget_units=10, by=ASHA)
    agent = await rig.service.delegate(root.token, AGENT, QUERY, budget_units=5)
    sub = await rig.service.delegate(agent.token, SUB, QUERY, budget_units=2)
    await rig.service.revoke(agent.claims.token_id, by=ASHA)
    assert await rig.service.verify(root.token) == root.claims  # the parent still works
    for token in (agent.token, sub.token):
        with pytest.raises(TokenRevokedError):
            await rig.service.verify(token)
    with pytest.raises(TokenRevokedError, match="delegated from was revoked"):
        await rig.service.verify(sub.token)


async def test_a_revocation_is_seen_by_another_process_sharing_the_cache(rig: Rig) -> None:
    issued = await rig.service.issue(ASHA, QUERY, budget_units=10, by=ASHA)
    elsewhere = rig.make()  # another worker: same key and cache store
    await rig.service.revoke(issued.claims.token_id, by=ASHA)
    with pytest.raises(TokenRevokedError):
        await elsewhere.verify(issued.token)


async def test_a_revocation_outlives_every_token_it_could_stop(rig: Rig) -> None:
    issued = await rig.service.issue(ASHA, QUERY, budget_units=10, by=ASHA, ttl_s=3600)
    await rig.service.revoke(issued.claims.token_id, by=ASHA)
    key = f"test:gov:revoked:{issued.claims.token_id}"
    assert rig.cache._entries[key][1] >= issued.claims.expires_at


# ------------------------------------------------------------------ the kill switch


async def test_the_kill_switch_refuses_every_token_issued_before_it(rig: Rig) -> None:
    assert (await rig.service.kill_switch()).engaged is False
    user = await rig.user_token()
    agent = (await rig.service.delegate(user, AGENT, QUERY, budget_units=1)).token
    rig.clock.advance(timedelta(seconds=5))
    switch = await rig.service.engage_kill_switch(by=ADMIN, reason="runaway agent")
    assert (switch.engaged, switch.cutoff) == (True, NOW + timedelta(seconds=5))
    assert await rig.service.kill_switch() == switch
    for token in (user, agent):
        with pytest.raises(TokenRevokedError, match="kill switch"):
            await rig.service.verify(token)
    with pytest.raises(TokenRevokedError):
        await rig.make().verify(user)  # every process sees it


async def test_tokens_issued_after_the_kill_switch_work(rig: Rig) -> None:
    await rig.service.engage_kill_switch(by=ADMIN)
    rig.clock.advance(timedelta(seconds=1))
    fresh = await rig.user_token()
    assert (await rig.service.verify(fresh)).principal == ASHA


# ------------------------------------------------------------------ audit


async def test_issuing_revoking_and_the_kill_switch_are_audited(rig: Rig) -> None:
    issued = await rig.service.issue(ASHA, QUERY, budget_units=10, by=ADMIN, ttl_s=60)
    child = await rig.service.delegate(issued.token, AGENT, QUERY, budget_units=2)
    await rig.service.revoke(child.claims.token_id, by=ASHA, reason="done")
    await rig.service.engage_kill_switch(by=ADMIN, reason="incident")
    entries = list(reversed(await rig.audit.entries(action_prefix="governance.token")))
    assert [(e.action, e.actor, e.subject) for e in entries] == [
        ("governance.token.issued", "user:u-root", issued.claims.token_id),
        ("governance.token.issued", "user:u-asha", child.claims.token_id),
        ("governance.token.revoked", "user:u-asha", child.claims.token_id),
        ("governance.token.kill_switch", "user:u-root", "all"),
    ]
    assert entries[0].details["principal"] == "user:u-asha"
    assert entries[1].details["lineage"] == [issued.claims.token_id]
    assert (entries[2].note, entries[3].note) == ("done", "incident")
    assert all(issued.token not in str(e.model_dump()) for e in entries)  # never the token


# ------------------------------------------------------------------ through the gateway


class Ask(ToolContract):
    text: str


class Answer(ToolContract):
    text: str


def _gateway(rig: Rig) -> ToolGateway:
    spec = ToolSpec(
        name="query.ask",
        version="1.0.0",
        summary="ask",
        description="ask",
        effect=Effect.READ,
        roles=frozenset({Role.ANALYST}),
        input_model=Ask,
        output_model=Answer,
        examples=({"text": "x"},),
    )

    async def handle(args: Ask, ctx: ToolContext) -> Answer:
        return Answer(text=f"{ctx.principal.subject_id}: {args.text}")

    return ToolGateway(
        CapabilityRegistry([Tool(spec, handle)]),
        rig.service,
        BudgetLedger(rig.cache, rig.clock),
        InMemoryApprovals(),
        rig.audit,
        rig.clock,
        delegation_max_depth=2,
    )


async def test_the_gateway_refuses_expired_revoked_and_killed_tokens(rig: Rig) -> None:
    gateway = _gateway(rig)
    user = await rig.user_token(ttl_s=60)
    agent = await rig.service.delegate(user, AGENT, QUERY, budget_units=5)
    ok = await gateway.call(agent.token, "query.ask", {"text": "hi"})
    assert (ok.decision, ok.output) == (Decision.ALLOWED, {"text": "agent-analyst: hi"})

    rig.clock.advance(timedelta(seconds=60))
    expired = await gateway.call(agent.token, "query.ask", {"text": "hi"})
    assert (expired.decision, expired.reason) == (Decision.DENIED, Reason.TOKEN_EXPIRED)

    fresh = await rig.user_token()
    await rig.service.revoke((await rig.service.verify(fresh)).token_id, by=ASHA)
    revoked = await gateway.call(fresh, "query.ask", {"text": "hi"})
    assert (revoked.decision, revoked.reason) == (Decision.DENIED, Reason.TOKEN_REVOKED)

    live = await rig.user_token()
    await rig.service.engage_kill_switch(by=ADMIN)
    killed = await gateway.call(live, "query.ask", {"text": "hi"})
    assert (killed.decision, killed.reason) == (Decision.DENIED, Reason.TOKEN_REVOKED)

    forged = await gateway.call("forged", "query.ask", {"text": "hi"})
    assert (forged.decision, forged.reason) == (Decision.DENIED, Reason.TOKEN_INVALID)


# ------------------------------------------------------------------ settings and the app


def test_the_container_signs_with_a_key_derived_from_the_auth_key(
    settings: Settings, telemetry: Telemetry
) -> None:
    assert settings.governance.token_signing_key is None  # .env.test leaves it unset
    container = build_container(settings, telemetry=telemetry)
    assert isinstance(container.tool_tokens, TokenService)
    assert container.tool_tokens._key == derive_key(
        settings.auth.jwt_signing_key.get_secret_value()
    )


def test_token_settings_are_checked() -> None:
    env_file = REPO / ".env.test"
    too_long = {"GOV_TOKEN_TTL_S": "7200", "GOV_TOKEN_MAX_TTL_S": "3600"}
    with pytest.raises(SettingsError, match=re.escape("GOV_TOKEN_TTL_S must not exceed")):
        load_settings(env_file, environ=too_long)
    with pytest.raises(SettingsError, match="at least 32 characters"):
        load_settings(env_file, environ={"GOV_TOKEN_SIGNING_KEY": "short"})
    custom = load_settings(env_file, environ={"GOV_TOKEN_SIGNING_KEY": "s" * 32})
    assert custom.governance.token_signing_key is not None


def test_production_needs_a_shared_cache() -> None:
    env = {"APP_ENV": "prod", "LLM_MODE": "live", "LLM_API_KEY": "k" * 12}
    with pytest.raises(SettingsError, match="APP_ENV=prod requires MEMORY_CACHE_URL"):
        load_settings(REPO / ".env.test", environ=env)
