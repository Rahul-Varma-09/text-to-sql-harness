"""The built-in tools bound to the services that serve them (P6.1). The specs and contracts
are ``harness.governance``'s; here each gets a handler over the container. Handlers trust
the gateway (P6.2) to have checked the caller and the input; they still act as the caller
(the principal's database role, conversation ownership), never as the service.
"""

from typing import Any

from harness.core import Dimension, Metric, NotFoundError, Scalar
from harness.governance import (
    ASK,
    CONVERSATION,
    DESCRIBE_MEMBER,
    DESCRIBE_OBJECT,
    EXPLAIN_CHANGE,
    SEARCH,
    AskColumn,
    AskInput,
    AskOutput,
    AskSection,
    CapabilityRegistry,
    ChangeBreakdown,
    ChangeSegment,
    ConversationInput,
    ConversationOutput,
    ConversationTurn,
    DescribeMemberInput,
    DescribeObjectInput,
    ExplainChangeInput,
    ExplainChangeOutput,
    MemberOutput,
    ObjectColumn,
    ObjectOutput,
    SearchHit,
    SearchInput,
    SearchOutput,
    Tool,
    ToolContext,
)


def _scalar(value: Any) -> Scalar | None:
    """A cell as a JSON scalar: decimals, dates and the like become text."""
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def build_capabilities(container: Any) -> CapabilityRegistry:
    """The registry of every built-in tool over ``container``, frozen. (``Any``: the
    container module imports this one, so the type would be circular.)"""

    async def ask(args: AskInput, ctx: ToolContext) -> AskOutput:
        pipeline = container.ask
        state = await pipeline.session(ctx.principal, args.session_id)
        out: dict[str, Any] = {"session_id": args.session_id, "turn": None}
        async for event in pipeline.ask(args.question, state, ctx.principal):
            match event.type:
                case "session":
                    out.update(session_id=event.session_id, turn=event.turn)
                case "lane" if event.clarification:
                    out["message"] = event.clarification
                case "query":
                    out["query"] = event.ir
                case "result":
                    fields = event.fields or ()
                    out["columns"] = tuple(
                        AskColumn(name=f.name, label=f.label, role=f.role, format=f.format)
                        for f in fields
                    )
                    out["rows"] = tuple(tuple(_scalar(v) for v in row) for row in event.rows)
                    out["truncated"] = event.truncated
                    out["sql"] = event.query.statement if event.query else None
                case "answer":
                    out["headline"] = event.answer.headline
                    out["sections"] = tuple(
                        AskSection(title=s.title, body=s.body) for s in event.answer.sections
                    )
                case "error":
                    out["message"] = event.message
                case "done":
                    out["outcome"] = event.outcome.value
                    if event.message and not out.get("message"):
                        out["message"] = event.message
        return AskOutput.model_validate(out)

    async def conversation(args: ConversationInput, ctx: ToolContext) -> ConversationOutput:
        state = await container.memory.load(args.session_id, ctx.principal)  # owner checked
        return ConversationOutput(
            session_id=state.session_id,
            turns=tuple(
                ConversationTurn(
                    number=t.number,
                    question=t.question,
                    status=t.status,
                    route=t.route,
                    headline=t.headline,
                    rows=t.rows,
                    query=t.ir,
                )
                for t in state.turns
            ),
        )

    async def search(args: SearchInput, _: ToolContext) -> SearchOutput:
        from harness.semantic import CardKind

        hits = await container.cards.index.search(
            args.text,
            top_k=args.top_k,
            kind=CardKind(args.kind) if args.kind else None,
            domain=args.domain,
        )
        return SearchOutput(
            hits=tuple(
                SearchHit(
                    ref=h.ref,
                    kind=h.kind.value,
                    title=h.title,
                    text=h.text,
                    domain=h.domain,
                    certified=h.certified,
                    score=h.score,
                )
                for h in hits
            )
        )

    async def describe_member(args: DescribeMemberInput, _: ToolContext) -> MemberOutput:
        model = await container.semantic.model()
        entity_name = args.ref.partition(".")[0]
        entity = model.entity(entity_name)
        member = model.resolve(args.ref)
        if entity is None or not isinstance(member, Metric | Dimension):
            raise NotFoundError(f"no metric or dimension {args.ref!r} in the semantic layer")
        metric = isinstance(member, Metric)
        return MemberOutput(
            ref=args.ref,
            kind="metric" if metric else "dimension",
            entity=entity.name,
            domain=entity.domain,
            description=member.description,
            synonyms=tuple(member.synonyms),
            certified=member.certified if isinstance(member, Metric) else False,
            aggregation=member.aggregation.value if isinstance(member, Metric) else None,
            format=member.format if isinstance(member, Metric) else None,
            type=member.type.value if isinstance(member, Dimension) else None,
        )

    async def describe_object(args: DescribeObjectInput, _: ToolContext) -> ObjectOutput:
        namespace, _dot, name = args.object.partition(".")
        detail = await container.catalog.object(args.source_id, namespace, name)
        columns = []
        for c in detail.column_views:
            profile = c.profile
            columns.append(
                ObjectColumn(
                    name=c.name,
                    native_type=c.native_type,
                    group=c.group.group if c.group else None,
                    description=c.description.text if c.description else c.comment,
                    null_share=profile.null_fraction if profile else None,
                    distinct=profile.distinct_estimate if profile else None,
                    top_values=tuple(str(v) for v, _n in profile.top_values) if profile else (),
                )
            )
        return ObjectOutput(
            source_id=args.source_id,
            object=args.object,
            kind=detail.kind.value,
            description=detail.description or detail.comment,
            estimated_rows=detail.estimated_rows,
            primary_key=detail.primary_key,
            columns=tuple(columns),
        )

    async def explain_change(args: ExplainChangeInput, ctx: ToolContext) -> ExplainChangeOutput:
        from app.insights import QueriesAs
        from harness.insights import ChangeRequest

        model = await container.semantic.model()
        e = await container.change_explainer.explain(
            ChangeRequest.model_validate(args.model_dump()),
            model,
            QueriesAs(container, ctx.principal),
        )
        return ExplainChangeOutput(
            metric=e.metric,
            per=e.per,
            weight=e.weight,
            kind=e.kind,
            baseline_start=e.baseline_period.start.isoformat(),
            baseline_end=e.baseline_period.end.isoformat(),
            current_start=e.current_period.start.isoformat(),
            current_end=e.current_period.end.isoformat(),
            baseline=e.baseline,
            current=e.current,
            change=e.change,
            change_pct=e.change_pct,
            breakdowns=tuple(
                ChangeBreakdown(
                    **b.model_dump(exclude={"segments"}),
                    segments=tuple(ChangeSegment(**s.model_dump()) for s in b.segments),
                )
                for b in e.breakdowns
            ),
            summary=e.summary,
            evidence=e.evidence,
            notes=e.notes,
        )

    tools = (
        Tool(ASK, ask),
        Tool(CONVERSATION, conversation),
        Tool(SEARCH, search),
        Tool(DESCRIBE_MEMBER, describe_member),
        Tool(DESCRIBE_OBJECT, describe_object),
        Tool(EXPLAIN_CHANGE, explain_change),
    )
    return CapabilityRegistry(tools).freeze()
