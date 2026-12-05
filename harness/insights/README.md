# harness.insights

Finding store and ranking, invariant rules, anomaly detection, contribution analysis, growth detectors, evidence re-validation, Laya verdicts, narration and approved delivery.

**Delivered in:** P7.1 (findings, store, ranking), P7.2 (invariant rules), P7.3 (anomalies),
P7.4 (contribution analysis), P7.5 (growth detectors), P7.6 (evidence re-validation),
P7.7 (Laya verdicts), P7.8 (narration), P7.9 (digests and delivery), P7.10 (the scheduled sweep); the HTTP API and the web pages
are P7.11 (`app/routers/insights.py`, `web/src/features/insights`)

## Public interface

Other modules import only `harness.insights` (names re-exported from `__init__.py`), never its submodules.

- `InsightsService(store, audit, clock, currency=, half_life_h=)` (`Container.insights`):
  `record(finding)`, `inbox(query) -> FindingPage`, `get(id)`, `accept(id, by, note)`,
  `dismiss(id, by, note)`.
- `RuleEngine(rules, runner, findings, clock, currency=, max_rows=)` (`Container.rule_engine`):
  `run(model) -> [RuleOutcome]`. `load_rules(dir) -> RuleSet`, `parse_rules(bytes)`,
  `Rule`, `LimitCheck`, `CompareCheck`, `RuleImpact`, `violations(rule, rows)`,
  `to_finding(...)`, the `QueryRunner` port (`run(ir) -> RuleRows`), `RuleError`.
- `AnomalyDetector(monitors, version, runner, findings, clock, today=, currency=, max_rows=)`
  (`Container.anomaly_detector`): `run(model) -> [MonitorOutcome]`. `load_monitors(path)`,
  `Monitor`, `detect(values, season=, threshold=, test_periods=, min_history=, direction=)`,
  `score(values, t, season)`, `theil_sen(xs, ys)`, `confidence(z, threshold)`, `periods(...)`.
- `ChangeExplainer(today=, max_rows=)` (`Container.change_explainer`):
  `explain(ChangeRequest, model, runner) -> ChangeExplanation` (with `Breakdown`s of
  `Contribution`s), `periods(request)`, `shape(request, model)`; the math alone:
  `split_additive`, `split_ratio` (`RatioCell`), `concentration`, `summarise`; `ExplainError`.
  Served to agents as the tool `insights.explain_change`.
- `GrowthDetector(detectors, version, runner, findings, clock, today=, currency=, max_rows=)`
  (`Container.growth_detector`): `run(model) -> [GrowthOutcome]`. `load_growth(path)`, the
  specs `PeerDetector`, `AffinityDetector`, `CohortDetector`, `ChannelDetector`
  (`GrowthSpec`), and the analyses alone: `lagging_peers`, `affinities` (`Pair`),
  `cohort_shifts`, `share_shifts`, `quantile`, `kendall_tau`, `trend_confidence`; `GrowthError`.
- `EvidenceValidator(runner, insights, clock, tolerance=)` (`Container.evidence_validator`):
  `check(finding) -> Validation` (nothing stored), `validate(id) -> Finding` (kept and
  audited). `recompute(evidence, ir, rows)`, `measure_of(evidence)`, `pinned(ir, date)`,
  `worst(statuses)`, `UnverifiableError`. `InsightsService.record_validation(id, v)`.
- `Laya(rules, thresholds, insights, clock)` (`Container.laya`): `judge(finding) ->
  Judgement` (verdict, facts, thresholds; nothing stored), `review(id) -> Finding` (kept and
  audited). `load_laya(dir) -> LayaRules`, `evaluate(finding, rules, thresholds, now)`,
  `facts(finding, now)`, `LayaRule`, `LayaError`. `LayaThresholds(defaults, events, audit,
  clock)` (`Container.laya_thresholds`): `for_domain(d)`, `overrides()`, `set(d, changes, by,
  note)`, `reset(d, by, note)`; `Thresholds`. `InsightsService.record_verdict(...)`.
- `Narrator(llm, skill, max_tokens=, repair_max=, grouping=, currency=)`
  (`Container.narrator`): `narrate(finding, model) -> Narration` (headline, what happened,
  why it matters, next step; `fallback`, `rejected`, `attempts`), `fact_sheet(finding,
  model) -> NarrationSheet`, `fallback(...)`; `build_fact_sheet`, `NARRATION_SKILL`.
- `DigestBuilder(insights, narrator, model, clock, max_items=, currency=, symbol=, grouping=)`
  (`Container.digests`): `select(...)`, `preview(domain=, limit=, min_impact=) -> Digest`,
  `build(finding_ids, domain=)`, `deliverable(id)`, `item(finding)`, `render(digest)`.
  `Delivery(builder, sender, tickets, audit, clock, recipient_domains=)`
  (`Container.delivery`): `send_digest(ids, recipients, reference=, by=, domain=, note=)`,
  `create_ticket(id, reference=, by=, priority=, assignee=, note=)`; `DigestError`.
- `Sweep(detectors, validator, laya, insights, audit, clock)` (`Container.sweep`):
  `run(model) -> SweepReport` (`StageReport` per detector, open findings, re-validated by
  status, verdicts by decision, failures).

The models and the store port live in `harness.core`: `Finding` (with `Evidence` and its
`Measure`, `Impact`, `Verdict`, `Validation`, `Disposition`), `FindingQuery`, `FindingPage`, `FindingStore`, and the ranking
functions `rank_key`, `rank_score`, `freshness`.

## Findings (P7.1)

A `Finding` is one actionable output: a mistake (an invariant broken, an anomaly) or a growth
opportunity, with the evidence to recompute it (P7.6), an estimated impact in money, a
confidence, the detector and its version, Laya's verdict (P7.7) and, once someone decides,
a `Disposition` (accepted or dismissed, by whom, when, why). `status` is `new` until then.

**Identity across sweeps.** A detector runs every night; the same problem found again must not
become a second inbox item. `Finding.fingerprint` hashes kind, detector, domain, metrics (in any
order), segment and the detector's `key` (the period, `2026-W47`, or the rule); the store keeps
one finding per fingerprint. Found again, it keeps its id, `first_seen_at`, disposition and
verdict (unless the new one brings a verdict) and takes the new evidence, impact, confidence,
wording and `detected_at`; `times_seen` counts the sightings. A dismissed finding found again
stays dismissed.

## Ranking

The inbox shows what is at stake first. `rank_score = |impact| × confidence × freshness`, with
freshness halving every `INSIGHTS_RANK_HALF_LIFE_H` hours since the finding was last detected
(a finding stamped after "now" counts as just found). `rank_key` orders:

1. findings with a money estimate before those without (a finding with no estimate scores
   `confidence × freshness`, and is never compared with money);
2. higher score first;
3. mistakes before growth;
4. newer first; then id, so the order is total and pages are stable.

Because decay halves every score alike, time alone never reorders two findings; it only
reorders against one stamped after "now". All impacts are in `INSIGHTS_CURRENCY`: the
service refuses a finding in another currency rather than rank it wrongly.

## The store

`FindingStore` (`StoreBundle.findings`): `record` (upsert by fingerprint), `get`, `page(query,
now=, half_life_h=)` (filters: category, kind, domains, statuses, verdict or `no_verdict`,
`min_impact` on |impact|; `limit`, `offset`; `total` across pages), `set_disposition`,
`set_verdict`. In memory (`InMemoryFindingStore`) or on Postgres (`findings` table, migration
`0007_findings`: the finding as JSON plus the columns the inbox filters and ranks by; the
ranking runs in SQL with the same order, so a page is one query). Recording takes an
advisory lock on the fingerprint, so two sweeps finding the same thing at once make one row.

## Invariant rules (P7.2)

Business rules the data must keep, as files: every `*.yaml` in `INSIGHTS_RULES_DIR`
(shipped: `insights/rules/starter.yaml`, four rules on the seed schema whose thresholds are
starting points for the Domain Heads to confirm; run against the seed warehouse through
Cube they find discounts over policy and cancellations over 10% overall, and three cities
billed below booked, and every finding's evidence query re-runs to the same value). A file has `version` and `rules`; a rule:

```yaml
- id: discounts-within-policy          # lowercase, dashes; unique across files
  title: Discounts above 20% of order value
  domain: sales
  type: compare                        # limit | compare
  query:                               # a QueryIR; one period, no time granularity
    metrics: [orders.discounts, orders.gross_order_value, orders.order_count]
    dimensions: [orders.payment_method]
    time: {dimension: orders.order_date, period: {kind: relative, unit: day, count: 7}}
  check: {left: orders.discounts, op: "<=", right: orders.gross_order_value, factor: 0.2}
  sample: orders.order_count           # records behind each row (the evidence's sample size)
  min_sample: 5                        # optional (default 1): smaller rows are skipped
  impact: {excess: true, basis: ...}   # optional: excess past the check, or {metric: m, factor: f}
  confidence: 0.9
  summary: "{segment}: discounts of {observed} against {expected} over {sample} orders."
```

- **`limit`**: `check: {metric, min?, max?}`; a row breaks it outside the bounds.
- **`compare`**: `check: {left, op, right, factor?, tolerance?}`; a row breaks it when
  `left <op> right x factor` is false by more than `tolerance`.

Every metric a rule names must be in its query. A row missing a value the check needs, or
the sample, is skipped (no data isn't a violation), and so is one summarising fewer than
`min_sample` records (too small to judge). A row with no value for a dimension is the
segment "<dimension> not set", never "overall": its evidence query filters `is_not_set`, and
its key carries it, so it is a finding of its own. Each rule's version is
`v<file version>@<hash of that rule>`, so changing one rule changes only its version.

**Loading** refuses bad YAML, unknown fields, a check that doesn't fit the type, a limit
without bounds or with min above max, an impact that is both or neither, a granular period,
and an id used twice (`RuleError`). **Running** first checks every query against the
semantic layer (`validate_ir`): a rule that no longer fits is `skipped` with the reasons,
never run half-right. A rule whose query fails (refused by the SQL validator, the source
down) is `failed`; the others still run. The outcomes say, per rule: `ok`, `violated`
(with the rows and violations), `skipped` or `failed`, and whether the result was cut at
the row cap.

**A violation becomes a finding**: kind `invariant_violation`, the rule's domain, metrics
(the checked ones) and confidence; the row's segment; title and summary filled in;
evidence with the observed and expected values, the sample, the time, a hash of the row,
and the rule's query **narrowed to that segment** (so P7.6 can recompute it); the impact
(`excess` = |observed - expected| x factor, or a money metric x factor) in
`INSIGHTS_CURRENCY`; `detector` `invariant_rules`, `detector_version` `<rule id>@<rule
version>`, and `key` the rule id: the same breach found tomorrow updates the same finding.

**Queries** run through the `QueryRunner` port. In the app, `app/insights.py`
(`SweepQueries`) plans, compiles, validates (EXPLAIN) and executes the IR like chat does,
as the service principal `insights-sweep` under `INSIGHTS_DB_ROLE`, without a model. The
nightly sweep that calls `RuleEngine.run` is P7.10.

## Anomaly detection (P7.3)

**Monitors** (`INSIGHTS_MONITORS_FILE`, shipped `insights/monitors.yaml`: weekly revenue,
orders and cancellations on the seed schema) say what to watch: `metric`, its `time`
dimension and `granularity`, `lookback` complete periods (the current, partial one is never
tested), optional `dimensions` (one series per segment) and `filters`, `season` (periods per
cycle: 7 for daily data with a weekly pattern), `good` (`up`/`down`/`none`), `alert`
(`up`/`down`/`both`), `threshold` (default 3.5), `test_periods` (default 1), `min_history`
(default 8) and, for a money metric, `impact`. A monitor whose lookback can't hold
`min_history`, two seasons and the tests is refused; one whose query no longer fits the
semantic layer, or that asks for an impact on a non-money metric, is skipped with the reason.

**The test**, per series, for each tested period against the periods before it:

1. trend: a **Theil-Sen** line (median of pairwise slopes; robust, and steady growth is the
   trend, not an anomaly);
2. season: the median of the detrended history at each position of the cycle;
3. residuals: history minus trend minus season; spread = 1.4826 × **MAD**, floored at 1% of
   the series' typical size (a flat history doesn't make every wobble infinite);
4. **robust z** = (observed - expected - median residual) / spread; an anomaly at |z| >=
   threshold in an alerted direction, once the history has `min_history` points and two
   seasons.

Medians, not means: a past spike doesn't inflate the spread and hide the next one. A sum or
count with no rows in a period is 0 (nothing happened); an average is missing (skipped).

**A finding** per anomalous period: kind `anomaly`; `growth` when it moved the good way,
else `mistake`; title "Weekly revenue fell in the week of 2026-11-23 (segment)"; confidence
0.5 at the threshold rising toward 0.99 with |z|; impact |observed - expected| × factor for
money monitors; evidence: the metric for that segment over exactly that period (an absolute
range, unset dimensions `is_not_set`), so re-running it gives the observed value, with the
expected value and the history length as the sample; key `<monitor>|<period start>`, so each
anomalous period is its own finding and finding it again updates it.

On the seed warehouse (through Cube) the three shipped monitors read 26 weeks each and find
the latest week normal: the seed has no planted anomaly; the synthetic tests cover detection.

## Contribution analysis (P7.4)

`explain_change`: a metric over two periods, the change split by each dimension asked for so
that the segments' parts **add up to the whole change**.

- **Additive** (`sum`, `count`): a segment's part is its own change.
- **Ratios**: `metric` `per` another (two sums or counts: cancelled orders per order), or an
  `avg` metric weighted by a count (`weight`, or its entity's count metric with the same
  filters; the count of the averaged column first). With `p` a segment's share of the weight
  and `r` its rate, the overall rate moves by **mix** `(p1 - p0) x (r0 - R0)` (its share
  moved) plus **rate** `p1 x (r1 - r0)` (its own rate moved), summed over segments exactly.
  A segment new this period takes `R0` as its baseline rate; one gone adds only mix.
- `count_distinct`, `min`, `max`: refused (`ExplainError`), since their segments don't add up.
  So are a time dimension as a split, unknown members, and a query the semantic layer refuses.

**Which dimension explains it**: each scores `sum(|c - e|) / (2 x sum(|c|))`, `e` being the
segment's proportional part (its share of the baseline, or of the current weight): 0 when
every segment moved alike, toward 1 when a small segment moved alone. Most explanatory
first; per dimension the `top` segments by |part| and the rest summed as `other`.

**Totals come from their own queries**: what the segments miss (a split cut at the row cap,
gaps in an average's column) is the `residual`, with a note, never folded in silently.
Floating-point noise below 1e-9 of the change shows as 0.

**Periods**: `current` (absolute or relative) against `baseline`, or by default the period
just before it (the same whole units for a relative period: last month against the month
before; the same number of days otherwise), or with `versus: year_ago` the same dates a year
earlier (29 February becomes the 28th). Both resolve to dates, so the result is reproducible.

**The result**: totals, change and change %, the breakdowns, every query as evidence
(2 per dimension plus the 2 totals), notes, and a one-paragraph summary naming the best
dimension's top movers with their share of the change (or, when moves much larger than the
net change offset each other, without shares) and, for a ratio, how much is mix and how
much rate.

**The tool** `insights.explain_change` (`harness.governance`, policy rule `explain-changes`)
runs the queries **as its caller**, under the caller's database role (`app/insights.py`
`QueriesAs`; the sweep's `SweepQueries` is the same with its service principal). The
Analyst (P9.4) calls it and drills down by adding the top segment as a filter.

On the seed warehouse (through Cube), the 30 days to 25 November against the 30 before:
revenue +1.5%, where larger moves by order status offset each other; cancellations per
order +0.169, by city mostly Bengaluru, 0.12 of it mix and 0.05 rate; every split adds back
to its total, and the top segment's numbers re-run exactly.

## Growth detectors (P7.5)

Where the business could grow, as `growth_opportunity` findings. Declared in
`INSIGHTS_GROWTH_FILE` (shipped: `insights/growth.yaml`, five detectors on the seed schema,
thresholds for the Domain Heads to confirm), each run through the semantic layer as the
sweep's principal. A detector that no longer fits the model (unknown members, a non-additive
metric where a sum is needed, a time dimension as a group, an impact on a non-money metric)
is `skipped` with the reasons; one whose query fails is `failed`; the others still run.

- **`peer`** (benchmarking): `metric` per `per` (two sums or counts) for each value of
  `peers` over `window`. A peer at least `min_volume` whose rate is past `threshold` robust
  z (median and 1.4826 x MAD, among at least `min_peers`) on the bad side of `good` is
  sized by closing the gap to the peers' `benchmark` quantile (0.75: the top quarter):
  `(benchmark - rate) x volume`, the impact when `impact` is set on a money metric.
  "Hyderabad lags its peers on revenue per order".
- **`affinity`** (baskets): lines of `count` grouped by `basket` and `item` over `window`;
  for items A, B over N baskets: confidence P(B|A), lift P(B|A)/P(B), and a two-proportion
  z of P(B|A) against P(B|not A). Pairs with at least `min_support` baskets together,
  `min_lift`, `min_confidence` and z `threshold` (one direction per pair, the stronger),
  the `max_findings` strongest. The baskets with A and no B are the cross-sell.
- **`cohort`** (shifts): members (`size`) by the `grain` they joined (`cohort`), and their
  `metric` per member at each age 0..`ages`-1 over the last `cohorts` complete periods;
  cohorts under `min_size` are left out. At each age the newest cohort to reach it is
  tested against at least `min_history` earlier cohorts at that age (robust z,
  `threshold`): ahead of them, find what changed; behind, the gap x members is the impact.
  `filters` apply to the activity.
- **`channel`** (shifts): each `channel`'s share of `metric` per `grain` over `periods`; a
  share that moved at least `min_shift` points on a Theil-Sen line and steadily (Kendall
  tau at least `min_tau`, same sign) is where demand is moving. Confidence: 0.5 at
  `min_tau`, 0.99 at a perfectly steady trend.

Every finding's evidence reproduces its numbers (the peer's rate over the window; the two
items' lines per basket; the cohort's activity in that period; the channel split per
period), and its key (`<id>|<peer>`, `<id>|<a>|<b>`, `<id>|<cohort start>|age<n>`,
`<id>|<channel>`) makes the same opportunity found again update one finding.
`detector_version` is `<type>:<id>@v<file version>@<hash>`.

Basket affinity needed order lines: the semantic model gained the `items` entity
(`silver.sz_items`: order id, item name, category and type, centre, created time; line
count, quantity, units shorted, item discount; joins to orders and centres).

On the seed warehouse (through Cube) all five run: peer benchmarking finds Hyderabad's
revenue per order at a third of the top quarter of cities (its evidence re-runs exactly),
and the others find nothing, as expected: the seed has few multi-line baskets and no
planted cohort or channel trend. The synthetic tests cover detection.

## Evidence re-validation (P7.6)

Before a finding is trusted (Laya's verdict, P7.7; a digest, P7.9) its evidence is re-run
**independently**: nothing the detector computed is reused. Each piece's query is planned,
compiled, checked by the SQL validator and executed again (the sweep's principal, the
`QueryRunner` port), and `observed` is recomputed from the fresh rows by the evidence's own
**`Measure`** (`harness.core`), which every detector now records:

| Measure | Recomputed as | Recorded by |
| --- | --- | --- |
| `value` | the metric in the one row (a sum or count with no rows is 0) | rules (the checked metric), anomalies |
| `ratio` | `metric / per` in the one row | peer benchmarking |
| `per_sample` | the metric / `sample_size` | cohort shifts |
| `pairs` | baskets holding both `items` of `dimension` | basket affinity |
| `share_trend` | `items[0]`'s share of the metric per period (zero-filled), at the last period of a Theil-Sen line | channel shifts |

Evidence from before P7.6 has no measure: one metric and no dimensions reads as `value`;
anything else is `unverifiable`. A relative period is resolved against the evidence's
`as_of` date; rules now record the dates they ran over (an absolute range), so their
evidence re-runs to the same rows tomorrow.

Per piece and for the finding (the worst wins): **verified** (within
`INSIGHTS_EVIDENCE_TOLERANCE`, relative, 0.001 by default), **mismatch** (the number moved:
tampered evidence, or the data changed since; the message says by how much), **unverifiable**
(more rows than the measure reads, a zero sample or denominator, a re-run cut at the row
cap), **failed** (the query didn't run). The `Validation` (status, a check per piece with the
observed and recomputed numbers, when, the tolerance) is kept on the finding
(`FindingStore.set_validation`; a new sighting brings new evidence and clears it) and
audited as `insights.finding.validated` (actor `insights:evidence`).

On the seed warehouse (through Cube) every finding the rules, monitors and growth detectors
make re-validates: four rule violations, the cancellations rule and Hyderabad's peer
finding, each re-run to the same number.

## Laya verdicts (P7.7)

Laya gives every finding a verdict: **approve** (fine to act on or send unseen), **hold**
(a person looks first) or **reject** (don't trust it). Deterministic and table-driven: rules
in files, no model.

**Facts** it judges by: `validation` (the evidence's latest re-run, P7.6, or `none`),
`confidence`, `sample_size` (the smallest among the evidence), `freshness_h` (hours since
the oldest evidence was computed), `impact` (|money|, 0 without), `money`, `kind`,
`category`, `domain`, `detector`, `times_seen`.

**Rules** (`LAYA_RULES_DIR`, every `*.yaml` in name order; shipped `laya/rules/default.yaml`):

```yaml
- id: small-sample
  verdict: hold                              # approve | hold | reject
  when: {sample_size: {lt: $min_sample}}     # every test must hold; {} always matches
  reason: Only {sample_size} records behind it; {min_sample} are wanted before acting unseen.
```

A test is a list (the fact is one of them) or comparisons (`lt`, `lte`, `gt`, `gte`, `eq`,
`ne`) against a number or a threshold (`$min_sample`, `$max_freshness_h`,
`$min_confidence`); reasons may name facts and thresholds. Loading refuses unknown facts,
comparisons on text facts, unknown thresholds, reasons naming unknown things, ids used twice
and an empty directory. Every matching rule counts; the most severe verdict wins (reject,
hold, approve) with all matching rules of that verdict as its reasons; nothing matching is
a hold (`laya:no-rule`). The shipped rules: a mismatch rejects; evidence not re-run (or
unverifiable, or failed), a sample under `$min_sample`, evidence older than
`$max_freshness_h` and confidence under `$min_confidence` hold; verified evidence otherwise
approves.

**Money never auto-approves**: an approve for a finding with a money impact becomes a hold
(`laya:money`), whatever the rules say (a property test tries rules that approve everything).

**Thresholds**: `LAYA_MIN_SAMPLE` (30), `LAYA_MAX_FRESHNESS_H` (24), `LAYA_MIN_CONFIDENCE`
(0.6) are the defaults. The Domain Head of a domain, and nobody else (not admins, not another
domain's head), may override any of them for that domain, clear one back to the default
(`None`) or reset them all; values are checked (`min_confidence` 0 to 1). Overrides are
events on `laya:thresholds` (no table; any instance sees them) and each change is audited as
`laya.thresholds.changed` with the values before and after and the note. The editor is P7.11.

**A verdict** records the rule ids, reasons and the rules version (`v<file versions>@<hash>`);
`review` keeps it on the finding and audits `insights.finding.judged` (actor `laya`) with the
decision, rules, version, the facts and the thresholds used. A person's accept or dismiss is
audited with Laya's verdict beside it: the pairs the agreement eval reads.

**One vocabulary**: held tool calls (P6.5 approvals) take the same approve / hold / reject
(it was approve / review / reject), so Laya's word means the same on a finding and on a call.

On the seed warehouse every finding is held: first because its evidence isn't re-run yet;
once re-validated (all verify), because the seed's samples are small (6 to 29 records
against 30).

## Narration (P7.8)

A finding explained to the person who acts on it, by the small model with the
`insight-narration` skill (`skills/insight-narration`, pinned in `SKILLS_PINNED`): JSON
`{headline, what_happened, why_it_matters, next_step}`.

The model writes from a **fact sheet** built from the finding: its kind, the detector's
title and summary, the segment, the evidence's period, the observed and expected values (in
the metric's format: money with `QUERY_CURRENCY_SYMBOL` and `QUERY_NUMBER_GROUPING`, a share
as a percentage) **named for what they are** (a rule's limit, "not the value it limits"; the
trend's expectation; the peers' benchmark; baskets by chance; earlier cohorts; the share at
the window's start), the difference and its share, the records behind it, the
estimated impact and its basis, the confidence, the evidence's re-check and Laya's verdict
with its reasons, and how often it has been found.

**Numbers are checked** like chat answers (P3.8, `harness.query` number reading): every
number in the narration must be one the sheet states, or a number in the detector's own
words, rounded no further than it is written (`₹1.1 lakh` for `₹1,11,723.12` passes; a
difference or ratio of the model's own doesn't, nor an ISO date not on the sheet). A
narration with others is sent back once with them named (`INSIGHTS_NARRATE_REPAIR_MAX`,
`INSIGHTS_NARRATE_MAX_TOKENS`); then, or when the model fails or answers malformed JSON, the
**template** writes it from the finding: its title and summary, the impact and basis, and a
next step that follows Laya (confirm the hold's reasons first; re-examine a rejected one).

**Kept, not re-bought**: a model-written narration is cached (`CacheStore`) for
`INSIGHTS_NARRATE_CACHE_TTL_S` under a hash of the skill, the token budget and the fact
sheet, so previewing a digest again, or explaining a finding twice, makes no model call;
a finding found again (a new sheet) is narrated afresh, and a template narration isn't kept
(the model is tried again next time). `INSIGHTS_NARRATE_MAX_TOKENS` (2500) leaves the small
model room to finish: at 800 a long narration was cut off and fell back to the template.
The digest (P7.9) and the inbox (P7.11) ask for narrations; they aren't stored on findings.
`make record` refreshes the recordings; the two in `tests/cassettes/insight_narration` were
written by hand (checked by the same guard) for the replay test until it does.

## Digests and delivery (P7.9)

**A digest** is the open findings worth a person's attention, narrated (P7.8) into one
Markdown message: a title naming the domain and date, the count and the estimated money at
stake, then per finding its headline, what happened, why it matters, the next step and a
status line (Laya's verdict, the evidence check, the confidence). `preview` picks open
findings (new or accepted) in inbox order (what's at stake first), for one domain or all,
at least `min_impact` when asked, never one Laya rejected, at most
`INSIGHTS_DIGEST_MAX_ITEMS`. Building one sends nothing.

**Delivery goes only through approved tools** (`harness.governance`, policy rule
`deliver-insights`, roles analyst, Domain Head, admin):

- `insights.preview_digest` (read, runs at once): the digest and its `finding_ids`.
- `insights.send_digest` (external): **exactly** the named findings to the recipients.
- `insights.create_ticket` (external): one finding as a ticket (title the narrated headline;
  body the narration, status line, impact and the finding's id and detector; labels
  `insights`, domain, kind, category; priority and assignee).

The gateway **holds** every external call (P6.5); it runs, as the caller, only when an
approver approves it, and a rejected or expired call never runs. While it waits, **Laya
reviews it** (`app/insights.py` `LayaReviewer`, the approvals' `ApprovalReviewer`): her
verdict on each finding it would send, the worst deciding, with the reasons of every
finding not approved, for the approver to read. When the approved call runs, each finding
must still be deliverable: one dismissed or rejected meanwhile fails the call and nothing
goes out. Recipients must be in `DELIVERY_RECIPIENT_DOMAINS` when it is set. Each delivery
is audited (`insights.digest.sent`, `insights.ticket.created`) as the caller.

**Where it goes** (`DELIVERY_ADAPTER`, the `DigestSender` and `TicketSink` ports in
`harness.core`): `outbox` writes each delivery as JSON under `DELIVERY_OUTBOX_DIR`
(`digests/`, `tickets/`; dev and integration); `memory` keeps them in the process (tests).
The approved call's id is the delivery's reference, so running it twice delivers once.
Email and tracker adapters come when a team picks theirs (backlog).

On the seed warehouse: detect, re-validate and judge, preview three findings
(₹3,70,887.92 at stake), `send_digest` held with Laya's "hold" on all three (small
samples), approved, and the digest written to the outbox.

## The sweep (P7.10)

What the module does on its own, in order, each `INSIGHTS_SCHEDULE_CRON` (Celery Beat,
`t2s.insights.sweep` on the `insights` queue; `harness.jobs`):

1. **detect**: the invariant rules, the anomaly monitors and the growth detectors, in turn;
2. **re-validate** every open finding (new or accepted) whose evidence hasn't been re-run
   since it was last found: a finding found again brings new evidence and loses its old
   check, so it is checked again, while one not found again keeps its check;
3. **judge** each one re-validated, with its domain's thresholds.

A detector that fails (its file can't be loaded, the source is down) is reported as a failed
stage and the others still run; a finding whose check can't run is validated `failed` and
Laya holds it. The report (each stage's outcomes, the open findings, re-validations by status,
verdicts by decision, failures) is the task's result and is audited as
`insights.sweep.completed` (actor `service:insights-sweep`). The sweep never delivers:
digests and tickets stay a person's call (P7.9).

On the stack (`tests/phase/p7`, T4) two sweeps over the seed find the same findings (seen
twice, none added), every one re-validated `verified` through Cube and judged both times.

## Audit

`insights.sweep.completed` (P7.10: the report's counts),
`insights.digest.sent` and `insights.ticket.created` (P7.9, actor the caller: findings,
recipients or ticket, channel),
`insights.finding.judged` (P7.7, actor `laya`: decision, rules, version, facts, thresholds),
`laya.thresholds.changed` (a Domain Head; before and after),
`insights.finding.validated` (P7.6: status and each check's numbers),
`insights.finding.detected` / `seen_again` (actor `detector:<name>`, with kind, domain,
times seen, confidence, impact) and `accepted` / `dismissed` (actor the person, note, and
Laya's verdict beside it: the pairs the agreement eval reads).

## Tests

- `testkit/contracts/findings.py` (`FindingStoreContract`): in memory (T2) and on Postgres
  (T3): first and later sightings, exact amounts, identity, the ranking order (checked
  against `rank_key`), time, every filter, paging, dispositions, unknown ids.
- `tests/unit/insights/test_rules.py` (T1): one fixture per rule type (compare with a
  factor, limit with a max, limit with both bounds and an impact metric, compare with a
  tolerance, equality without dimensions), skipped rows, every loader refusal, rule
  versions, directories, the shipped rules against the seed model, and the engine:
  findings with evidence, the same breach updating one finding, failed and unfit rules.
- `tests/unit/insights/test_anomaly.py` (T1): synthetic series with planted spikes and
  drops (against a weekly season, a trend, a past outlier, a flat history, gaps), no alarms
  on 40 clean seeded series, why the season matters, history and direction rules, periods
  and labels, monitor loading, the shipped monitors against the seed model, and the
  detector: findings, categories, segments with zero-filled weeks and unset values, one
  finding per period, unfit and failing monitors.
- `tests/unit/insights/test_contribution.py` (T1): known decompositions (additive, pure mix,
  pure rate, mixed, new and gone segments, a property test that mix and rate always sum to
  the rate change), concentration, then the explainer over an in-memory order table with
  planted drivers: a drop traced to its segment (and an even split scoring 0), top and
  other, a mix shift in a ratio, an average with its count, a cut result's residual,
  filters, offsetting and flat moves, no data; baseline periods; every refusal.
  `tests/unit/app/test_capabilities.py`: the tool through the registry, as the caller.
- `tests/unit/insights/test_growth.py` (T1): known answers for each detector (a peer far
  behind sized against the top quarter, lower-is-better, alike/few/small peers; a planted
  basket pair with lift 3 and chance pairs ignored, the gates; a cohort ahead and one
  behind, too little history; a steady channel shift and a one-period spike), the file
  and fit refusals, the shipped detectors against the seed model, and the engine: findings
  with evidence and keys for every type, found again updating one, unfit and failing.
- `tests/unit/insights/test_evidence.py` (T1): the rule engine and the peer, basket and
  channel detectors over a small in-memory warehouse; every finding's evidence re-runs to
  its number. Tampered numbers, a query pointed at another segment, a swapped measure and
  changed data are mismatches; a failing source fails; a cut result, evidence with no
  measure and more than one row, and a zero sample are unverifiable; the worst piece
  decides; relative periods are pinned; measures say what they need. The finding-store
  contract (in memory and on Postgres) keeps a validation until new evidence clears it.
- `tests/unit/insights/test_laya.py` (T1): a verdict table (approve, money held, mismatch
  rejected, not re-run, failed, unverifiable, sample under and at the bar, stale, unsure,
  reject over hold, several holds, money with a mismatch), reasons, facts, no rule
  matching, money never approved (property test, even under rules that approve
  everything), every loader refusal and versions; thresholds: a Domain Head's override
  changes only their domain's verdicts and persists, other heads, admins and analysts are
  refused, bad values refused, clearing and resetting, every change audited; review keeps
  and audits the verdict beside a person's call.
- `tests/unit/insights/test_narration.py` (T1, scripted model): the fact sheet (money,
  shares, grouping), a narration kept on the first turn, made-up numbers (a new amount, a
  ratio, a wrong percentage, an ISO date) sent back once and fixed, still wrong falling back,
  malformed answers and an outage falling back, the template by verdict.
  `test_narration_replay.py` (replayed responses through the real LLM factory): accepted
  first time, every number on the sheet, impact called an estimate.
- `tests/unit/insights/test_delivery.py` (T1, the real container with a scripted model):
  a digest and a ticket held at the gateway with nothing delivered until approved, Laya's
  verdict attached, the approved run as the caller and audited; a rejected call sends
  nothing; viewers and bad addresses refused; a finding dismissed meanwhile fails the run;
  the preview's selection (order, domain, limit, minimum impact, Laya's rejects left out);
  the Markdown; refusals; allowed recipient domains and once-only delivery; the outbox.
- `tests/unit/insights/test_sweep.py` (T1, scripted detectors and warehouse): detect,
  re-validate, judge (approve, a mismatch rejected, money held), only what is new since the
  last check rechecked, closed findings left alone, failing stages reported while the others
  run, a source down while checking holds. `tests/unit/jobs/test_celery_app.py`: the
  schedule, its queue, malformed crons, the eager task. `tests/phase/p7/test_scheduled_sweep.py`
  (T4): the task end to end on the stack, twice.
- `tests/unit/insights/test_findings.py` (T1): fingerprints, status and disposition,
  freshness and score, money before no money, a property test that the order is total, input-
  order-free and unchanged by time, and the service (audit, currency, the clock, labels).
