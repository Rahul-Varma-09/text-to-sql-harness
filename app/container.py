"""Composition root: builds the concrete services the app runs with, from settings."""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property
from pathlib import Path
from uuid import UUID

from app.auth import build_enterprise_auth
from app.caches import build_cache
from app.capabilities import build_capabilities
from app.compilers import build_compiler
from app.configuration import persistent
from app.delivery import build_delivery
from app.forecast import ChatForecasts, ForecastQueries
from app.index_status import IndexProgress
from app.infra import build_infra_monitor
from app.insights import LayaReviewer, SweepQueries
from app.llm import build_llm
from app.orchestrators import Lane, build_orchestrators
from app.refresh_gate import RefreshGate
from app.sources import source_adapter_factory
from app.stores import build_stores
from app.vectors import build_vectors
from harness.agents import (
    ANALYST_KIND,
    ANALYST_SKILL,
    ANALYST_TOOLS,
    GROWTH_KIND,
    GROWTH_SKILL,
    GROWTH_TOOLS,
    STEWARD_KIND,
    STEWARD_SKILL,
    STEWARD_TOOLS,
    AgentInvestigator,
    analyst_profile,
    check_advice,
    deadline_budget,
    growth_profile,
    steward_check,
    steward_profile,
)
from harness.auth import SessionService
from harness.config import Settings, format_mismatches
from harness.configuration import ConfigurationService, SettingsBook
from harness.core import (
    CacheStore,
    Clock,
    EnterpriseAuth,
    LlmClient,
    QueryCompiler,
    Responder,
    StoreBundle,
    SystemClock,
    TaskEnvelope,
    TaskResult,
    TaskRun,
    UserStore,
    VectorStore,
)
from harness.evals import ReportHistory
from harness.forecast import (
    EXPLAINER_SKILL,
    Backtester,
    ForecastExplainer,
    ForecastPipeline,
    ForecastService,
    ModelOptions,
    ModelSet,
    Publisher,
    Reconciler,
    ScenarioRunner,
    SeriesBuilder,
    build_models,
    load_series,
)
from harness.governance import (
    ApprovalService,
    BudgetLedger,
    CapabilityRegistry,
    TokenService,
    ToolGateway,
    load_policy,
)
from harness.infra import InfraMonitor
from harness.insights import (
    NARRATION_SKILL,
    AnomalyDetector,
    ChangeExplainer,
    Delivery,
    DigestBuilder,
    EvidenceValidator,
    GrowthDetector,
    InsightsService,
    Laya,
    LayaThresholds,
    Narrator,
    RuleEngine,
    Sweep,
    Thresholds,
    load_growth,
    load_laya,
    load_monitors,
    load_rules,
)
from harness.jobs import CeleryJobs, InlineJobs, JobQueue, create_producer
from harness.knowledge import (
    Calibrator,
    CatalogBrowser,
    ColumnGroupStage,
    ConfidenceModel,
    EnrichmentStage,
    IngestionService,
    ProfileStage,
    RelationshipStage,
    ReviewQueue,
    RunSummary,
    ScoringStage,
    SourceAdapterFactory,
    SourceRegistry,
    TierPolicy,
    ValueIndex,
    load_glossary,
)
from harness.memory import SessionMemory, TaskBoard
from harness.observability import (
    CostLedger,
    Telemetry,
    Tracer,
    UsageCostRecorder,
    configure_tracing,
    load_prices,
)
from harness.orchestration import (
    AgentLimits,
    AgentProfile,
    AgentRuntime,
    FinishCheck,
    GovernedOrchestrator,
    OverdueTasks,
    TaskContext,
    TaskHandler,
)
from harness.query import (
    SQL_SKILL_PREFIX,
    AskPipeline,
    Composer,
    DeltaGenerator,
    Executor,
    InputGuard,
    IRGenerator,
    Planner,
    ResultCache,
    Retriever,
    Router,
    SemanticCache,
    SourcePool,
    SqlGenerator,
    SqlLane,
    SqlValidator,
)
from harness.semantic import (
    DRAFTING_SKILL,
    CardIndex,
    CardService,
    CubeModelWriter,
    DraftBook,
    DraftingService,
    IndexRebuild,
    MetricDrafter,
    SemanticService,
    YamlSemanticStore,
)
from harness.skills import ActiveSkill, SkillLoader, SkillRegistry, load_skill, parse_pins

log = logging.getLogger(__name__)

IR_SKILL = "query-ir-generation"
"""The skill IR generation follows; its version comes from SKILLS_PINNED."""
COMPOSE_SKILL = "answer-composition"
"""The skill the answer composer follows (P3.8)."""
DELTA_SKILL = "query-ir-delta"
"""The skill follow-up deltas follow (P3.9)."""


class _Children:
    """Where agents start child tasks (P9.6): the interactive governed orchestrator, looked up
    when a child is submitted, so building an agent never builds the orchestrators before
    every task kind is registered."""

    def __init__(self, container: Container) -> None:
        self._container = container

    async def submit(self, envelope: TaskEnvelope, token: str) -> TaskRun:
        return await self._container.orchestrators["interactive"].submit(envelope, token)

    async def wait(self, task_id: UUID, timeout_s: float) -> TaskRun:
        return await self._container.orchestrators["interactive"].wait(task_id, timeout_s)


@dataclass(frozen=True)
class Container:
    settings: Settings
    clock: Clock
    telemetry: Telemetry
    stores: StoreBundle
    usage: UsageCostRecorder
    costs: CostLedger
    """Every LLM call's cost kept, summed and watched against budgets (P10.5)."""
    llm: LlmClient
    auth: SessionService
    """Login through the enterprise auth service; sessions, people, database roles."""
    enterprise_auth: EnterpriseAuth
    sources: SourceRegistry
    ingestion: IngestionService
    catalog: CatalogBrowser
    review: ReviewQueue
    calibration: Calibrator
    semantic: SemanticService
    """The semantic store, validated against the catalog (P2.5)."""
    vectors: VectorStore
    cards: CardService
    """Three-level cards over the semantic model and catalog, in the vector store (P2.8)."""
    cube_model: CubeModelWriter | None
    """Generates the Cube model into CUBE_MODEL_DIR (P2.13); None with SEMANTIC_ENGINE=native."""
    """Tier threshold recommendations from reviewed decisions (P2.4)."""
    """What needs a person, ranked; bulk decisions (P2.3)."""
    """Read views of the catalog for the Catalog browser."""
    router: Router
    """Input guard and lane decision for every question (P3.2)."""
    retriever: Retriever
    """What IR generation sees of the semantic model for a question, within budget (P3.3)."""
    ir_generator: IRGenerator
    """QueryIR from a question and its retrieval, with repair turns (P3.4)."""
    planner: Planner
    """A validated QueryIR to a plan: dates, limits, member types, source (P3.5)."""
    compiler: QueryCompiler | None
    """Plans to the source's SQL and their results (P3.5); None until one is configured."""
    sql_validator: SqlValidator
    """The last check before compiled SQL runs: read-only, allow-listed, role, cost (P3.6)."""
    source_pool: SourcePool
    """Open source adapters for EXPLAIN (P3.6); closed when the app stops."""
    executor: Executor | None
    """Runs validated plans as the user's role; summary and chart (P3.7). None with no
    compiler."""
    composer: Composer
    """The written answer, every number checked against the facts (P3.8)."""
    memory: SessionMemory
    """Conversations as event streams; the working set follow-ups build on (P3.9)."""
    delta_generator: DeltaGenerator
    """Follow-ups as changes to the previous query (the L0 lane, P3.9)."""
    cache: CacheStore
    """Redis with MEMORY_CACHE_URL, else in memory (P3.10); closed when the app stops."""
    retriever_tracer: Tracer
    """The query plane's tracer (spans ``query.*``)."""
    result_cache: ResultCache
    """Rows of a validated statement by role, reused while fresh (P3.10)."""
    semantic_cache: SemanticCache
    """Whole answers by resolved plan, model version and scope (P3.10)."""
    jobs: JobQueue
    """Background work: Celery when CELERY_BROKER_URL is set, else run in the request."""
    tool_tokens: TokenService
    """Capability tokens for the gateway (P6.4): signed, revocable, with the kill switch."""
    approvals: ApprovalService
    """Tool calls held for a person's approval (P6.5), on the event store."""
    skill_slots: dict[str, ActiveSkill]
    """The pipeline's skills (P9.2): the pinned SKILL.md at build, then the registry's active
    version from start-up on, swapped by ``refresh_skills``."""
    configuration: ConfigurationService
    """Tunable settings saved in the metadata store (the Configuration page)."""
    refresh_gate: RefreshGate = field(default_factory=RefreshGate)
    index_progress: IndexProgress = field(default_factory=IndexProgress)
    """Lets one rebuild of what derives from the semantic store run at a time."""

    def infra_monitor(self) -> InfraMonitor:
        """Probes for every component this deployment uses (the Infra page). Cheap to build:
        nothing connects until ``check``."""
        return build_infra_monitor(
            self.settings,
            clock=self.clock,
            stores=self.stores,
            vectors=self.vectors,
            cache=self.cache,
            sources=self.sources,
            producer=self.jobs.producer if isinstance(self.jobs, CeleryJobs) else None,
        )

    @property
    def users(self) -> UserStore:
        return self.stores.users

    async def refresh_indexes(self) -> None:
        """Bring the cards, the value index and the Cube model up to date with the semantic
        store and catalog, which may have changed while the app was down (a fresh vector
        store starts empty, and retrieval would then see only names the question spells out),
        or on request (``POST /semantic/index/rebuild``). Only new or changed documents are
        embedded. It goes through ``RefreshGate`` like a change does, so it never runs beside
        another refresh, and reports progress; cached answers are kept (the model didn't
        change). A failure is logged and leaves the old index."""
        await self.refresh_gate.request(self._refresh_derived, values=True)

    async def semantic_changed(self, *, values: bool = True) -> None:
        """Bring what is derived from the semantic store up to date after a change: the
        cards, the value index (unless ``values`` is False: a certification changes no
        value), the semantic cache (answers built on the old model are dropped) and the Cube
        model. Runs in the background after a save, one run at a time: changes made during a
        run are picked up by one more run after it (``RefreshGate``). A failure leaves the
        previous version in place and is logged, and the next change or rebuild retries."""
        self.refresh_gate.model_changed = True
        await self.refresh_gate.request(self._refresh_derived, values=values)

    def rebuild_requested(self) -> None:
        """A rebuild was asked for: show it as queued until its run starts."""
        self.index_progress.queue()

    async def _refresh_derived(self, values: bool) -> None:
        changed, self.refresh_gate.model_changed = self.refresh_gate.model_changed, False
        progress = self.index_progress.start(values=values, at=self.clock.now())
        progress.expect(1)  # the Cube model, regenerated last
        result: IndexRebuild | None = None
        error = ""
        try:
            if values:
                result = await self.cards.refresh_all(progress)
            else:
                result = IndexRebuild(cards=await self.cards.refresh(progress), values=None)
        except Exception as exc:
            log.exception("refreshing the cards and value index failed")
            error = f"refreshing the cards and value index failed: {exc}"
        else:
            log.info("retrieval indexes: %s", result)
        if changed:
            try:
                dropped = await self.semantic_cache.invalidate()  # built on the old model
                log.info("semantic change: %d cached answers dropped", dropped)
            except Exception:
                log.exception("clearing the semantic cache failed")
        progress.at("Regenerating the Cube model")
        await self.regenerate_cube_model()
        progress.advance()
        self.index_progress.finish(
            at=self.clock.now(), result=result, error=error, more=self.refresh_gate.pending
        )

    async def close_stores(self) -> None:
        """Close the stores once the cost writes still in flight have landed: the ledger
        writes in the background, and a call's cost written after its pool closed is lost."""
        await self.costs.flush()
        await self.stores.close()

    async def regenerate_cube_model(self) -> None:
        if self.cube_model is None:
            return
        try:
            result = await self.cube_model.write()
        except Exception:
            log.exception("generating the Cube model failed")
            return
        for skipped in result.skipped:
            log.warning("Cube model leaves out %s: %s", skipped.entity, skipped.reason)
        if result.written or result.removed:
            log.info("Cube model: wrote %s, removed %s", result.written, result.removed)

    async def warm_compiler(self) -> None:
        """Cube compiles its model per database role on the first request; do it now."""
        if self.compiler is None:
            return
        roles = {s.role for s in self.settings.sources.values() if s.role}
        try:
            await self.compiler.warm(roles)
        except Exception:
            log.exception("warming the query compiler failed")

    @cached_property
    def capabilities(self) -> CapabilityRegistry:
        """Every agent-facing tool (P6.1), frozen; the gateway (P6.2) serves it."""
        return build_capabilities(self)

    def agent(
        self, profile: AgentProfile, *, finish_check: FinishCheck | None = None
    ) -> AgentRuntime:
        """An agent of ``profile`` on the governed path (P9.3): the frontier model, the tool
        catalogue, the task board scoped to each task, the AGENT_* limits, and what its final
        answer must satisfy. Register its ``handler()`` under ``profile.kind`` in
        ``task_handlers``."""
        a = self.settings.agent
        return AgentRuntime(
            profile,
            self.llm,
            self.capabilities.describe(),
            self.task_board,
            self.clock,
            AgentLimits(
                breaker_failures=a.breaker_failures,
                repeat_limit=a.repeat_limit,
                chars_per_token=a.chars_per_token,
                observation_chars=a.observation_chars,
                final_reserve_tokens=a.final_reserve_tokens,
                deadline_margin_s=a.deadline_margin_s,
                delegate_wait_s=a.delegate_wait_s,
            ),
            finish_check=finish_check,
            delegator=_Children(self),
        )

    @cached_property
    def task_handlers(self) -> dict[str, TaskHandler]:
        """Task kinds the in-process orchestrator runs; features add theirs (insights sweeps
        in P7, agents in P9) before the first task starts."""
        return {
            ANALYST_KIND: self._analyst,
            GROWTH_KIND: self._growth_advisor,
            STEWARD_KIND: self._metadata_steward,
        }

    async def _analyst(self, envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
        """The Analyst (P9.4), with its skill's active version as it is now."""
        profile = analyst_profile(
            self.skill_slots[ANALYST_SKILL],
            turn_max_tokens=self.settings.agent.analyst_turn_max_tokens,
        )
        return await self.agent(profile).run(envelope, ctx)

    async def _growth_advisor(self, envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
        """The Growth Advisor (P9.5): its answer is refused until every suggestion carries a
        complete test design."""
        profile = growth_profile(
            self.skill_slots[GROWTH_SKILL],
            turn_max_tokens=self.settings.agent.advisor_turn_max_tokens,
        )
        return await self.agent(profile, finish_check=check_advice).run(envelope, ctx)

    async def _metadata_steward(self, envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
        """The Metadata Steward (P9.7): read-only tools; its answer is refused until its
        proposals hold (fields its kinds may change, at most AGENT_STEWARD_MAX_PROPOSALS)."""
        a = self.settings.agent
        profile = steward_profile(
            self.skill_slots[STEWARD_SKILL], turn_max_tokens=a.steward_turn_max_tokens
        )
        check = steward_check(a.steward_max_proposals)
        return await self.agent(profile, finish_check=check).run(envelope, ctx)

    @cached_property
    def metadata_steward(self) -> AgentInvestigator:
        """Requests to work through a source's leftovers, handed to the Metadata Steward."""
        a = self.settings.agent
        return AgentInvestigator(
            STEWARD_KIND,
            "Metadata Steward",
            self.orchestrators["interactive"],
            self.tool_tokens,
            self.task_board,
            self.clock,
            scopes=STEWARD_TOOLS,
            budget=deadline_budget(
                self.clock,
                max_steps=a.steward_max_steps,
                max_input_tokens=a.steward_max_input_tokens,
                max_output_tokens=a.steward_max_output_tokens,
                tool_units=a.steward_tool_units,
                deadline_s=a.steward_deadline_s,
            ),
            tool_units=a.steward_tool_units,
            poll_s=a.poll_interval_s,
            skill=lambda: self.skill_slots[STEWARD_SKILL].ref,
        )

    @cached_property
    def growth_advisor(self) -> AgentInvestigator:
        """Requests for growth advice handed to the Growth Advisor (P9.5)."""
        a = self.settings.agent
        return AgentInvestigator(
            GROWTH_KIND,
            "Growth Advisor",
            self.orchestrators["interactive"],
            self.tool_tokens,
            self.task_board,
            self.clock,
            scopes=GROWTH_TOOLS,
            budget=deadline_budget(
                self.clock,
                max_steps=a.advisor_max_steps,
                max_input_tokens=a.advisor_max_input_tokens,
                max_output_tokens=a.advisor_max_output_tokens,
                tool_units=a.advisor_tool_units,
                deadline_s=a.advisor_deadline_s,
            ),
            tool_units=a.advisor_tool_units,
            poll_s=a.poll_interval_s,
            skill=lambda: self.skill_slots[GROWTH_SKILL].ref,
        )

    @cached_property
    def analyst_investigator(self) -> AgentInvestigator:
        """L3 questions handed to the Analyst on the interactive lane (P9.4)."""
        a = self.settings.agent
        return AgentInvestigator(
            ANALYST_KIND,
            "Analyst",
            self.orchestrators["interactive"],
            self.tool_tokens,
            self.task_board,
            self.clock,
            scopes=ANALYST_TOOLS,
            budget=deadline_budget(
                self.clock,
                max_steps=a.analyst_max_steps,
                max_input_tokens=a.analyst_max_input_tokens,
                max_output_tokens=a.analyst_max_output_tokens,
                tool_units=a.analyst_tool_units,
                deadline_s=a.analyst_deadline_s,
            ),
            tool_units=a.analyst_tool_units,
            poll_s=a.poll_interval_s,
            skill=lambda: self.skill_slots[ANALYST_SKILL].ref,
        )

    @cached_property
    def insights(self) -> InsightsService:
        """Findings recorded, ranked and decided (P7.1)."""
        return InsightsService(
            self.stores.findings,
            self.stores.audit,
            self.clock,
            currency=self.settings.insights.currency,
            half_life_h=self.settings.insights.rank_half_life_h,
        )

    @cached_property
    def rule_engine(self) -> RuleEngine:
        """Invariant rules (P7.2) from INSIGHTS_RULES_DIR; a bad file fails here."""
        return RuleEngine(
            load_rules(Path(self.settings.insights.rules_dir)),
            SweepQueries(self),
            self.insights,
            self.clock,
            currency=self.settings.insights.currency,
            max_rows=self.settings.query.max_rows,
            today=self.planner.today,
        )

    @cached_property
    def anomaly_detector(self) -> AnomalyDetector:
        """Anomaly monitors (P7.3) from INSIGHTS_MONITORS_FILE; a bad file fails here."""
        version, monitors = load_monitors(Path(self.settings.insights.monitors_file))
        return AnomalyDetector(
            monitors,
            version,
            SweepQueries(self),
            self.insights,
            self.clock,
            today=self.planner.today,
            currency=self.settings.insights.currency,
            max_rows=self.settings.query.max_rows,
        )

    @cached_property
    def growth_detector(self) -> GrowthDetector:
        """Growth detectors (P7.5) from INSIGHTS_GROWTH_FILE; a bad file fails here."""
        version, detectors = load_growth(Path(self.settings.insights.growth_file))
        return GrowthDetector(
            detectors,
            version,
            SweepQueries(self),
            self.insights,
            self.clock,
            today=self.planner.today,
            currency=self.settings.insights.currency,
            max_rows=self.settings.query.max_rows,
        )

    @cached_property
    def evidence_validator(self) -> EvidenceValidator:
        """Findings' evidence re-run independently (P7.6), as the sweep's principal."""
        return EvidenceValidator(
            SweepQueries(self),
            self.insights,
            self.clock,
            tolerance=self.settings.insights.evidence_tolerance,
        )

    @cached_property
    def laya_thresholds(self) -> LayaThresholds:
        """LAYA_* defaults, with each Domain Head's overrides for their domain (P7.7)."""
        laya = self.settings.laya
        defaults = Thresholds(
            min_sample=laya.min_sample,
            max_freshness_h=laya.max_freshness_h,
            min_confidence=laya.min_confidence,
        )
        return LayaThresholds(defaults, self.stores.events, self.stores.audit, self.clock)

    @cached_property
    def laya(self) -> Laya:
        """Verdicts on findings (P7.7) from LAYA_RULES_DIR; a bad rules file fails here."""
        return Laya(
            load_laya(Path(self.settings.laya.rules_dir)),
            self.laya_thresholds,
            self.insights,
            self.clock,
        )

    @cached_property
    def metric_drafts(self) -> DraftingService:
        """Metrics drafted from the sources' query logs (P2.6); accepted ones are saved
        uncertified, and only a Domain Head certifies them."""
        s = self.settings.semantic
        return DraftingService(
            self.semantic,
            DraftBook(self.stores.events, self.clock),
            MetricDrafter(
                self.llm,
                self.skill_slots[DRAFTING_SKILL],
                batch=s.draft_batch,
                max_tokens=s.draft_max_tokens,
            ),
            self.clock,
            lookback=timedelta(days=s.draft_lookback_days),
            log_limit=s.draft_log_limit,
            min_statements=s.draft_min_statements,
            max_new=s.draft_max_new,
        )

    @cached_property
    def narrator(self) -> Narrator:
        """Findings explained by the small model with insight-narration (P7.8)."""
        return Narrator(
            self.llm,
            self.skill_slots[NARRATION_SKILL],
            max_tokens=self.settings.insights.narrate_max_tokens,
            repair_max=self.settings.insights.narrate_repair_max,
            grouping=self.settings.query.number_grouping,
            currency=self.settings.query.currency_symbol or "",
            cache=self.cache,
            cache_ttl_s=self.settings.insights.narrate_cache_ttl_s,
        )

    @cached_property
    def digests(self) -> DigestBuilder:
        """Digests of open findings, narrated (P7.9); building one sends nothing."""
        return DigestBuilder(
            self.insights,
            self.narrator,
            self.semantic.model,
            self.clock,
            max_items=self.settings.insights.digest_max_items,
            currency=self.settings.insights.currency,
            symbol=self.settings.query.currency_symbol or "",
            grouping=self.settings.query.number_grouping,
        )

    @cached_property
    def delivery(self) -> Delivery:
        """Approved digests and tickets out of the harness (P7.9), audited."""
        sender, tickets = build_delivery(self.settings.delivery, self.clock)
        return Delivery(
            self.digests,
            sender,
            tickets,
            self.stores.audit,
            self.clock,
            recipient_domains=self.settings.delivery.recipient_domains,
        )

    @cached_property
    def sweep(self) -> Sweep:
        """The scheduled insights sweep (P7.10): detect, re-validate, judge."""
        return Sweep(
            (
                ("invariant_rules", lambda: self.rule_engine),
                ("anomaly", lambda: self.anomaly_detector),
                ("growth", lambda: self.growth_detector),
            ),
            self.evidence_validator,
            self.laya,
            self.insights,
            self.stores.audit,
            self.clock,
        )

    @cached_property
    def series_builder(self) -> SeriesBuilder:
        """Forecast series (P8.1) from FORECAST_SERIES_FILE; a bad file fails here."""
        version, specs = load_series(Path(self.settings.forecast.series_file))
        return SeriesBuilder(
            specs,
            version,
            ForecastQueries(self),
            today=self.planner.today,
            max_rows=self.settings.query.max_rows,
            max_series=self.settings.forecast.max_series,
            tolerance=self.settings.forecast.coherence_tolerance,
            tracer=Tracer("forecast", self.telemetry.provider),
        )

    @cached_property
    def forecast_models(self) -> ModelSet:
        """The forecast model set (P8.2) from FORECAST_MODELS and its options."""
        f = self.settings.forecast
        options = ModelOptions(
            arima_max_order=f.arima_max_order,
            gbm_rounds=f.gbm_rounds,
            gbm_depth=f.gbm_depth,
            gbm_learning_rate=f.gbm_learning_rate,
        )
        return ModelSet(
            build_models(f.models, options),
            levels=f.intervals,
            simulations=f.simulations,
            seed=f.seed,
        )

    @cached_property
    def backtester(self) -> Backtester:
        """Rolling-origin backtests and model selection (P8.3)."""
        f = self.settings.forecast
        return Backtester(
            self.forecast_models,
            folds=f.backtest_folds,
            min_train=f.backtest_min_train,
            horizon_days=f.horizon_days,
            tracer=Tracer("forecast", self.telemetry.provider),
        )

    @cached_property
    def reconciler(self) -> Reconciler:
        """Hierarchical reconciliation (P8.4) by FORECAST_RECONCILE_METHOD."""
        return Reconciler(
            self.settings.forecast.reconcile_method,
            tracer=Tracer("forecast", self.telemetry.provider),
        )

    @cached_property
    def publisher(self) -> Publisher:
        """Publish gate and intervals (P8.5), reconciling after the gate."""
        f = self.settings.forecast
        return Publisher(
            self.reconciler,
            self.clock,
            margin=f.publish_margin,
            levels=f.intervals,
            tracer=Tracer("forecast", self.telemetry.provider),
        )

    @cached_property
    def forecaster(self) -> ForecastPipeline:
        """Every forecast series built, backtested, gated, reconciled and published."""
        return ForecastPipeline(self.series_builder, self.backtester, self.publisher)

    @cached_property
    def scenarios(self) -> ScenarioRunner:
        """Forecast scenarios (P8.6), recomputed from a stored pipeline run."""
        return ScenarioRunner(
            self.backtester,
            self.publisher,
            max_adjustments=self.settings.forecast.scenario_max_adjustments,
            tracer=Tracer("forecast", self.telemetry.provider),
        )

    @cached_property
    def forecast_explainer(self) -> ForecastExplainer:
        """Forecasts explained by the small model with forecast-explainer (P8.7)."""
        f = self.settings.forecast
        return ForecastExplainer(
            self.llm,
            self.skill_slots[EXPLAINER_SKILL],
            max_tokens=f.explain_max_tokens,
            repair_max=f.explain_repair_max,
            grouping=self.settings.query.number_grouping,
            currency=self.settings.query.currency_symbol or "",
            cache=self.cache,
            cache_ttl_s=f.explain_cache_ttl_s,
        )

    @cached_property
    def forecast_service(self) -> ForecastService:
        """Forecasts run, stored and read (P8.8): the explorer, scenarios, chat."""
        return ForecastService(
            self.forecaster,
            self.stores.forecasts,
            self.scenarios,
            self.forecast_explainer,
            self.semantic.model,
        )

    @cached_property
    def eval_history(self) -> ReportHistory:
        """The eval runs in EVAL_REPORT_DIR, for the Evals page (P10.8)."""
        return ReportHistory(Path(self.settings.evals.report_dir))

    @cached_property
    def skills_registry(self) -> SkillRegistry:
        """Skill versions, hashes, eval scores; promote and roll back (P9.1)."""
        s = self.settings.skills
        return SkillRegistry(
            self.stores.skills,
            self.stores.audit,
            self.clock,
            promote_metric=s.promote_metric,
            promote_tolerance=s.promote_tolerance,
        )

    @cached_property
    def skill_loader(self) -> SkillLoader:
        """Active skills only, listed then loaded on demand (P9.2)."""
        return SkillLoader(self.skills_registry)

    async def refresh_skills(self) -> list[str]:
        """Point the pipeline's skill slots at the registry's active versions; the refs that
        changed. Called at start-up and after a promotion or rollback."""
        changed = await self.skill_loader.refresh(self.skill_slots)
        if changed:
            log.info("skills now active in the pipeline: %s", ", ".join(changed))
        return changed

    async def sync_skills(self) -> None:
        """Register SKILLS_DIR's versions; a skill edited without a new version is logged. With
        META_DB_STARTUP_WRITES=false only check them: the deployment SQL registers them."""
        skills_dir, pins = Path(self.settings.skills.dir), parse_pins(self.settings.skills.pinned)
        if not self.settings.stores.meta_db_startup_writes:
            checked = await self.skills_registry.check(skills_dir, pins)
            for ref in [*checked.unregistered, *checked.unpinned_missing]:
                log.error(
                    "skill %s isn't registered; run docs/deployment/sql/postgres_startup_rows.sql",
                    ref,
                )
            for mismatch in checked.mismatched:
                log.error(
                    "skill %s is registered with other content (%s, the file is %s); "
                    "a changed skill needs a new metadata.version",
                    mismatch.ref,
                    mismatch.registered_hash[:12],
                    mismatch.file_hash[:12],
                )
            for folder, error in checked.invalid.items():
                log.error("skill folder %s can't be read: %s", folder, error)
            return
        report = await self.skills_registry.sync(skills_dir, pins)
        for mismatch in report.mismatched:
            log.error(
                "skill %s changed without a new metadata.version (registered %s, file %s); "
                "it isn't registered",
                mismatch.ref,
                mismatch.registered_hash[:12],
                mismatch.file_hash[:12],
            )
        for folder, error in report.invalid.items():
            log.error("skill folder %s can't be read: %s", folder, error)
        if report.registered:
            log.info("skills registered: %s", ", ".join(report.registered))

    @cached_property
    def change_explainer(self) -> ChangeExplainer:
        """Contribution analysis (P7.4): ``insights.explain_change``."""
        return ChangeExplainer(today=self.planner.today, max_rows=self.settings.query.max_rows)

    @cached_property
    def task_board(self) -> TaskBoard:
        """Every task as it stands, live (P6.9); the API starts and stops it."""
        return TaskBoard(
            self.stores.events, self.stores.notifier, size=self.settings.orchestration.board_size
        )

    @cached_property
    def overdue_tasks(self) -> OverdueTasks:
        """Records tasks cut off mid-run as failed once their deadline has passed; the API
        starts it on the board's unfinished tasks."""
        return OverdueTasks(
            self.stores.events,
            self.clock,
            grace_s=self.settings.orchestration.overdue_grace_s,
        )

    @cached_property
    def orchestrators(self) -> dict[Lane, GovernedOrchestrator]:
        """The governed way to start a task, per lane (P6.7)."""
        return build_orchestrators(self)

    @cached_property
    def gateway(self) -> ToolGateway:
        """The only way agents and outside callers reach a tool (P6.2): deny by default."""
        return ToolGateway(
            self.capabilities,
            self.tool_tokens,
            BudgetLedger(self.cache, self.clock),
            self.approvals,
            self.stores.audit,
            self.clock,
            delegation_max_depth=self.settings.governance.delegation_max_depth,
            policy=load_policy(
                Path(self.settings.governance.policy_file),
                self.capabilities,
                default=self.settings.governance.default,
            ),
            tracer=Tracer("governance", self.telemetry.provider),
        )

    @property
    def ask(self) -> AskPipeline:
        """The query plane end to end (P3.11), from the components above; built per use, so
        a test that swaps a component gets a pipeline with it."""
        return AskPipeline(
            router=self.router,
            retriever=self.retriever,
            ir_generator=self.ir_generator,
            delta_generator=self.delta_generator,
            planner=self.planner,
            compiler=self.compiler,
            validator=self.sql_validator,
            explain_source=self.source_pool.get,
            executor=self.executor,
            composer=self.composer,
            memory=self.memory,
            semantic_cache=self.semantic_cache,
            result_cache=self.result_cache,
            model=self.semantic.model,
            unrestricted_roles=frozenset(s.role for s in self.settings.sources.values() if s.role),
            forecasts=ChatForecasts(self.forecast_service),
            investigator=self.analyst_investigator if self.settings.agent.l3_enabled else None,
            sql_lane=self.sql_lane if self.settings.query.l2_enabled else None,
            tracer=self.retriever_tracer,
        )

    @cached_property
    def sql_lane(self) -> SqlLane:
        """L2 (P5.1): SQL written for the question over the pruned schema, one
        ``sql-fallback-<engine>`` skill per source engine that has one pinned."""
        q = self.settings.query
        skills = {
            name.removeprefix(SQL_SKILL_PREFIX): slot
            for name, slot in self.skill_slots.items()
            if name.startswith(SQL_SKILL_PREFIX)
        }
        return SqlLane(
            SqlGenerator(
                self.llm,
                skills,
                max_tokens=q.l2_max_tokens,
                max_rows=q.max_rows,
                tracer=self.retriever_tracer,
            ),
            self.stores.catalog,
            engines={sid: source.adapter for sid, source in self.settings.sources.items()},
            max_tables=q.l2_schema_max_tables,
            max_columns=q.l2_schema_max_columns,
            max_rows=q.max_rows,
            timeout_s=q.l2_timeout_s,
            repair_max=q.repair_max,
            tracer=self.retriever_tracer,
        )


def build_container(
    settings: Settings,
    *,
    clock: Clock | None = None,
    telemetry: Telemetry | None = None,
    stores: StoreBundle | None = None,
    source_adapters: SourceAdapterFactory | None = None,
    llm: LlmClient | None = None,
    vectors: VectorStore | None = None,
    llm_fake_responses: Mapping[str, Responder] | None = None,
    llm_wrap: Callable[[LlmClient, UsageCostRecorder, Clock], LlmClient] | None = None,
    set_global_tracing: bool = False,
    base_settings: Settings | None = None,
) -> Container:
    """Stores are built here but opened in the app's lifespan (they may need the event loop).
    ``llm_fake_responses`` scripts the model by purpose with LLM_MODE=fake, metered like any
    other model (the eval oracle). ``base_settings``: the settings from .env alone, when
    ``settings`` has values saved on the Configuration page applied (default: the same)."""
    for problem in format_mismatches(settings):
        log.warning("%s", problem)
    clock = clock or SystemClock()
    telemetry = telemetry or configure_tracing(
        settings.observability, settings.app, set_global=set_global_tracing
    )
    stores = stores or build_stores(settings)
    vectors = vectors or build_vectors(settings)
    semantic_store = YamlSemanticStore(Path(settings.semantic.store_dir))
    adapters = source_adapters or source_adapter_factory(settings, clock)
    tracer = Tracer("knowledge", telemetry.provider)
    cache = build_cache(settings)
    prices = load_prices(settings.observability.llm_prices_file)
    obs = settings.observability
    costs = CostLedger(
        stores.events,
        cache,
        stores.audit,
        clock,
        currency=prices.currency,
        daily_budget=obs.cost_daily_budget,
        user_daily_budget=obs.cost_user_daily_budget,
        thresholds=obs.cost_alert_thresholds,
        retention_days=obs.cost_retention_days,
        key_prefix=settings.cache.key_prefix,
    )
    usage = UsageCostRecorder(prices, forward=(costs.consume,))
    fakes = {"fake_responses": llm_fake_responses} if llm_fake_responses is not None else {}
    llm = llm or build_llm(
        settings, usage_sink=usage, clock=clock, tracer=Tracer("llm", telemetry.provider), **fakes
    )
    if llm_wrap is not None:  # the agent evals put their replay or recording around it (P9.8)
        llm = llm_wrap(llm, usage, clock)
    ingest = settings.ingest
    card_index = CardIndex(vectors)
    value_index = ValueIndex(stores.catalog, vectors, max_distinct=ingest.value_max_distinct)
    query_tracer = Tracer("query", telemetry.provider)
    compiler = build_compiler(settings, clock)
    pins = parse_pins(settings.skills.pinned)
    slots = {
        name: ActiveSkill(load_skill(Path(settings.skills.dir), name, pins))
        for name in (
            IR_SKILL,
            DELTA_SKILL,
            COMPOSE_SKILL,
            NARRATION_SKILL,
            EXPLAINER_SKILL,
            ANALYST_SKILL,
            GROWTH_SKILL,
            STEWARD_SKILL,
            DRAFTING_SKILL,
            # L2's SQL skill per engine (P5.1): each sql-fallback-<engine> pinned
            *sorted(n for n in pins if n.startswith(SQL_SKILL_PREFIX)),
        )
    }
    compose_skill = slots[COMPOSE_SKILL]
    ingestion = IngestionService(
        settings.sources,
        stores.catalog,
        adapters,
        clock,
        stages=[
            ProfileStage(ingest.sample_rows),
            ColumnGroupStage(
                status_max_distinct=ingest.status_max_distinct,
                min_confidence=ingest.group_min_confidence,
                glossary=load_glossary(
                    Path(ingest.glossary_file) if ingest.glossary_file else None
                ),
            ),
        ],
        source_stages=[
            RelationshipStage(
                overlap_sample_rows=ingest.overlap_sample_rows,
                min_overlap=ingest.overlap_min_ratio,
                min_confidence=ingest.relationship_min_confidence,
                query_log_lookback=timedelta(days=ingest.query_log_lookback_days),
                query_log_limit=ingest.query_log_limit,
            ),
            EnrichmentStage(
                llm,
                batch_columns=ingest.enrich_batch_columns,
                sample_values=ingest.enrich_sample_values,
                max_tokens=ingest.enrich_max_tokens,
            ),
            # last: scores every open artifact from its evidence and the join graph
            ScoringStage(
                ConfidenceModel.default(min_overlap=ingest.overlap_min_ratio),
                TierPolicy(
                    conf_high=ingest.conf_high,
                    conf_low=ingest.conf_low,
                    impact_cut=ingest.impact_cut,
                    spotcheck_rate=ingest.spotcheck_rate,
                ),
            ),
        ],
        stale_after_s=settings.celery.task_time_limit_s,
        exclude=ingest.exclude_tables,
        tracer=tracer,
    )
    reviewer = LayaReviewer()
    semantic = SemanticService(semantic_store, stores.catalog, stores.audit, clock)
    enterprise_auth = build_enterprise_auth(settings)

    async def semantic_domains() -> frozenset[str]:
        return frozenset(e.domain for e in (await semantic.model()).entities)

    container = Container(
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        stores=stores,
        usage=usage,
        costs=costs,
        llm=llm,
        auth=SessionService(
            stores.users, enterprise_auth, settings.auth, clock, domains=semantic_domains
        ),
        enterprise_auth=enterprise_auth,
        sources=SourceRegistry(
            settings.sources,
            stores.catalog,
            adapters,
            clock,
            connect_timeout_s=ingest.connect_timeout_s,
            tracer=tracer,
        ),
        ingestion=ingestion,
        catalog=CatalogBrowser(stores.catalog),
        review=ReviewQueue(stores.catalog, clock),
        semantic=semantic,
        vectors=vectors,
        cube_model=(
            CubeModelWriter(semantic_store, stores.catalog, Path(settings.cube.model_dir))
            if settings.semantic.engine == "cube"
            else None
        ),
        cards=CardService(semantic_store, stores.catalog, card_index, value_index),
        calibration=Calibrator(
            stores.catalog,
            clock,
            conf_high=ingest.conf_high,
            conf_low=ingest.conf_low,
            target_precision=ingest.target_precision,
            hide_precision=ingest.hide_precision,
            min_samples=ingest.recalibration_min_samples,
        ),
        router=Router(
            llm,
            InputGuard(max_chars=settings.query.max_question_chars),
            max_tokens=settings.query.router_max_tokens,
            tracer=query_tracer,
        ),
        retriever=Retriever(card_index, value_index, settings.retrieval, tracer=query_tracer),
        ir_generator=IRGenerator(
            llm,
            slots[IR_SKILL],
            max_tokens=settings.query.ir_max_tokens,
            repair_max=settings.query.repair_max,
            max_rows=settings.query.max_rows,
            tracer=query_tracer,
        ),
        planner=Planner(
            {sid: source.adapter for sid, source in settings.sources.items()},
            clock,
            max_rows=settings.query.max_rows,
            timezone=settings.query.timezone,
        ),
        compiler=compiler,
        sql_validator=SqlValidator(
            {sid: source.role for sid, source in settings.sources.items()},
            {sid: source.query_roles for sid, source in settings.sources.items()},
            max_rows_scanned=settings.query.max_rows_scanned,
            tracer=query_tracer,
        ),
        source_pool=SourcePool(settings.sources, adapters),
        executor=(
            Executor(
                compiler,
                top_n=settings.query.summary_top_n,
                max_bars=settings.query.chart_max_bars,
                max_series=settings.query.chart_max_series,
                label_chars=settings.query.chart_label_chars,
                tracer=query_tracer,
            )
            if compiler is not None
            else None
        ),
        composer=Composer(
            llm,
            compose_skill,
            max_tokens=settings.query.compose_max_tokens,
            repair_max=settings.query.compose_repair_max,
            preview_rows=settings.query.compose_preview_rows,
            grouping=settings.query.number_grouping,
            currency=settings.query.currency_symbol or "",
            tracer=query_tracer,
        ),
        memory=SessionMemory(stores.events, clock),
        cache=cache,
        retriever_tracer=query_tracer,
        result_cache=ResultCache(cache, clock, ttl_s=settings.cache.ttl_s, tracer=query_tracer),
        semantic_cache=SemanticCache(
            cache,
            clock,
            ttl_s=settings.cache.ttl_s,
            answer_style=lambda: (
                f"{compose_skill.content_hash}:"
                f"{settings.query.number_grouping}:{settings.query.currency_symbol or ''}"
            ),
            tracer=query_tracer,
        ),
        delta_generator=DeltaGenerator(
            llm,
            slots[DELTA_SKILL],
            max_tokens=settings.query.delta_max_tokens,
            repair_max=settings.query.repair_max,
            max_rows=settings.query.max_rows,
            tracer=query_tracer,
        ),
        jobs=_jobs(settings, ingestion),
        tool_tokens=_tool_tokens(settings, cache, stores, clock),
        approvals=ApprovalService(
            stores.events,
            stores.audit,
            clock,
            ttl_s=settings.governance.approval_ttl_s,
            approver_roles=frozenset(settings.governance.approver_roles),
            reviewer=reviewer,
        ),
        skill_slots=slots,
        configuration=ConfigurationService(
            SettingsBook(stores.events, clock),
            stores.audit,
            clock,
            base=base_settings or settings,
            running=settings,
            persistent=persistent(settings),
        ),
    )
    reviewer.bind(container)
    return container


def _tool_tokens(
    settings: Settings, cache: CacheStore, stores: StoreBundle, clock: Clock
) -> TokenService:
    governance = settings.governance
    return TokenService(
        key=governance.token_signing_key.get_secret_value(),
        algorithm=governance.token_algorithm,
        issuer=settings.app.name,
        cache=cache,
        audit=stores.audit,
        clock=clock,
        key_prefix=settings.cache.key_prefix,
        default_ttl_s=governance.token_ttl_s,
        max_ttl_s=governance.token_max_ttl_s,
        delegation_max_depth=governance.delegation_max_depth,
    )


def _jobs(settings: Settings, ingestion: IngestionService) -> JobQueue:
    if settings.celery.broker_url is not None:
        return CeleryJobs(create_producer(settings))

    async def run(source_id: str, force: bool) -> RunSummary:
        return await ingestion.run(source_id, force=force)

    return InlineJobs(run)
