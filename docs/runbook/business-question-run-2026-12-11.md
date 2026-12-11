# Question-set run, 11 Dec 2026

All 44 questions in [business-question-set.md](business-question-set.md) were run through
the ask pipeline (the same path as the chat), each in a new conversation, as the admin user
under the `harness_ro` database role, against the dev warehouse (generated data) and the dev
Cube. The run took 22 minutes.

## Outcome

| Outcome | Semantic (L1) | SQL fallback (L2) | Analyst (L3) | Total |
|---|---|---|---|---|
| Answered | 2 | 1 | 10 | **13** |
| Cannot answer | 23 | 5 | 0 | **28** |
| Failed | 1 | 2 | 0 | **3** |
| Total | 26 | 8 | 10 | 44 |

Of the 13 answered, only a few give a usable finding (1.4, 3.5, 8.3, and 2.9 in part). The
Analyst's answers are honest: it checks the premise and says when the data can't settle
the question, instead of guessing. But eight of its ten answers conclude "I can't tell".

## What stops the questions, most important first

### 1. Search doesn't return the cube the question needs

The step that picks which cubes and members the model sees misses the right cube, and the
model then rightly says the measure doesn't exist. Checked directly for 8 questions:

| Question | Needs | Returned? |
|---|---|---|
| 1.2 service rating vs re-attempts | `customer_feedback` | no |
| 1.5 slowest top-90 trips | `top90_shipments` | no |
| 2.1 incentive per shipment | `monthly_da_incentives` | no |
| 2.5 part-time share vs on-time | `fc_productivity` | no |
| 4.5 demand vs capacity | `fc_productivity` | no |
| 5.3 most-shorted articles | `items` | no |
| 6.3 plan vs actual resources | `da_productivity` | no |
| 2.2 complaint penalties by associate | `da_daily_incentives` | yes, but `da_id` was among 167 members dropped |

What the search results showed:
- Every question picked the same two domains (`operations`, `sales`), so the domain step
  doesn't narrow anything.
- The member budget (`RETRIEVAL_BUDGET_MEMBERS=3400` tokens) drops 85 to 356 members per
  question. Very wide cubes take most of it: `fc_scorecards` has about 150 measures, and
  `competitor_prices` (25 price measures) shows up in unrelated questions (1.2, 2.5, 4.5).

**Fixed after the run** (`harness/query/retrieval.py`): a member name in the question used
to "name" its entity, and named entities always got a place, ahead of what search found.
`city` is a dimension on 14 cubes, so "by customer city" named all 14 and pushed out
`customer_feedback`, which search had ranked first. Now only entity names, synonyms and
vocabulary terms guarantee a place; a member name ranks its member, and votes for its entity
only when it is a metric or a multi-word dimension that few cubes share. Coverage of the
cubes each question lists, over the 39 questions with an Objects line:

| Search | `RETRIEVAL_MAX_ENTITIES` | Cubes found | Questions fully covered | Avg. tokens |
|---|---|---|---|---|
| Before | 4 | 81/127 (64%) | 11/39 | 3,560 |
| After | 4 | 85/127 (67%) | 13/39 | 3,291 |
| After | 6 | 100/127 (79%) | 19/39 | 3,748 |

(Before, the 64% is partly luck: questions often showed 15 cubes, with up to 356 members
dropped to fit.) Still missed: cubes vector search itself ranks low (`fc_productivity` for
2.5 at 16th, `da_productivity` for 6.3 at 26th), and near-twin cubes (daily and monthly
incentives) that just miss the cut at 4.

### 2. A refusal on the semantic path is final

The router picks one path up front and prefers the semantic path when in doubt. When that
path says it can't answer (23 times), the question isn't passed to the SQL fallback or the
Analyst. Several of these (1.1, 1.3, 2.7, 3.3, 5.5, 6.2) are cross-fact questions the
fallback or the Analyst was made for.

### 3. The SQL fallback sees too little schema

It shows at most 6 tables (`QUERY_L2_SCHEMA_MAX_TABLES`) and each table's first 40 columns
(`QUERY_L2_SCHEMA_MAX_COLUMNS`). On wide tables the column it needs is cut:
- 3.2: `open_km` and `trip_total_shipments` on `silver.sz_trip` were not shown.
- 4.2: no promised delivery time was shown on shipments.
- 7.1: a question over five master tables couldn't see `sz_fc_master_da`.
- 5.2: stock by centre (`sz_outofstockviewv2`) wasn't among the tables shown.

### 4. Answers cut off at the token limit

All 3 failures are the model running out of output tokens (`stop reason max_tokens`): once
writing the semantic query (1.6) and twice writing SQL (6.1, 6.4, limit
`QUERY_L2_MAX_TOKENS=1500`). The user sees only "Something went wrong while working out the
query."

### 5. Gaps in the semantic model

Real gaps, separate from search:
- **Quantities modelled as dimensions**, so they can't be summed: `vehicles.crate_capacity`
  (3.1), requested, allocated and packed quantities on `stock_transfer_allocations` (5.4).
- **No ratio measures**: on-time rate, fill rate, repeat rate, orders per vehicle (3.7, 4.6).
- **Missing joins**: `vehicle_turnaround` to transporters or vehicles (3.3),
  `purchase_documents` to `material_postings` (5.5), the error tables to `vehicles` (7.2),
  `shopper_productivity` to `fc_scorecards` (6.2).
- **No leaver date** the SQL fallback could find for attrition (2.8), though the
  `employees` cube defines a `leavers` measure.
- **Partial answers refused whole**: 4.1 could answer revenue by segment and city, and
  refused because the "rising rate" part couldn't be answered.

### 6. The Analyst is slow and expensive for what it finds

10 investigations, 35 s to 232 s each (2.6 came close to its deadline), 33k to 102k input
tokens each. Its tool for asking data questions goes through the same search, so it hits
issue 1 again from inside.

### 7. The dev data

- The generated data has no home-delivery rows after 16 Nov 2026, so "last week" questions
  (8.1) have nothing to explain.
- The data is sparse around rule-change dates (2.6), and segments include empty values
  (4.3: discounts are 94% of gross order value, a generated-data artefact).

## Answers worth reading

- **1.4** (Analyst, 6 steps): FC00008 loses the most sales value to short, missing and
  damaged items; it couldn't link that to out-of-stock percentage.
- **3.5** (SQL fallback, 19 s): 31 drivers with an expired licence are still assigned to a
  current trip, with their transporter; some have no transporter recorded.
- **8.3** (Analyst): the premise was wrong. Incentive spend per delivered shipment fell
  20% from October to November (0.92 to 0.74), rather than rising.
- **8.2** (Analyst): complaint penalties carry no city, so "rising in Mumbai" can't be
  checked.
- **2.9** (Analyst): gave night-shift share per centre, but couldn't link it to late
  deliveries.

## Every question

| # | Path | Outcome | Time | Why |
|---|---|---|---|---|
| 1.1 | L1 | cannot answer | 6 s | on-time rate and rating not found (search) |
| 1.2 | L1 | cannot answer | 13 s | `customer_feedback` not returned (search) |
| 1.3 | L1 | cannot answer | 9 s | penalties per associate per day only; cross-fact |
| 1.4 | L3 | answered | 132 s | FC00008 loses most; no link to stock-outs found |
| 1.5 | L1 | cannot answer | 6 s | `top90_shipments` not returned (search) |
| 1.6 | L1 | failed | 9 s | output token limit |
| 2.1 | L1 | cannot answer | 6 s | `monthly_da_incentives` not returned (search) |
| 2.2 | L1 | cannot answer | 5 s | `da_id` dropped by the member budget |
| 2.3 | L3 | answered | 35 s | can't tell |
| 2.4 | L1 | answered | 36 s | totals only; no month-on-month per centre |
| 2.5 | L1 | cannot answer | 7 s | `fc_productivity` not returned (search) |
| 2.6 | L3 | answered | 232 s | can't tell; data too sparse |
| 2.7 | L1 | cannot answer | 4 s | no badge-loss-by-leave measure; cross-fact |
| 2.8 | L2 | cannot answer | 6 s | no leaver date found |
| 2.9 | L3 | answered | 108 s | night share yes; link to lateness no |
| 3.1 | L1 | cannot answer | 8 s | crate capacity is a dimension |
| 3.2 | L2 | cannot answer | 12 s | trip km columns cut from the schema |
| 3.3 | L1 | cannot answer | 6 s | no join from turnaround to transporters |
| 3.4 | L1 | cannot answer | 8 s | can't count distinct penalised trips |
| 3.5 | L2 | answered | 19 s | 31 drivers with expired licences on trips |
| 3.6 | L1 | cannot answer | 6 s | no box loading-exception measure |
| 3.7 | L1 | cannot answer | 6 s | no orders-per-vehicle ratio |
| 4.1 | L1 | cannot answer | 8 s | "rising" part refused the whole question |
| 4.2 | L2 | cannot answer | 8 s | no promised delivery time shown |
| 4.3 | L1 | answered | 24 s | discounts by method and segment |
| 4.4 | L1 | cannot answer | 8 s | no cohort retention |
| 4.5 | L1 | cannot answer | 6 s | `fc_productivity` not returned (search) |
| 4.6 | L1 | cannot answer | 5 s | no repeat rate |
| 5.1 | L3 | answered | 106 s | can't compare prices row by row |
| 5.2 | L2 | cannot answer | 10 s | stock by centre not among the tables shown |
| 5.3 | L1 | cannot answer | 6 s | `items` not returned (search) |
| 5.4 | L1 | cannot answer | 5 s | quantities are dimensions |
| 5.5 | L1 | cannot answer | 7 s | no PO-to-posting join or measure |
| 6.1 | L2 | failed | 17 s | output token limit |
| 6.2 | L1 | cannot answer | 6 s | no join between the two facts |
| 6.3 | L1 | cannot answer | 6 s | `da_productivity` not returned (search) |
| 6.4 | L2 | failed | 15 s | output token limit |
| 7.1 | L2 | cannot answer | 9 s | 6-table schema limit |
| 7.2 | L1 | cannot answer | 5 s | error tables not joined to vehicles |
| 8.1 | L3 | answered | 97 s | no data for last week |
| 8.2 | L3 | answered | 67 s | premise can't be checked (no city) |
| 8.3 | L3 | answered | 39 s | premise wrong: spend fell 20% |
| 8.4 | L3 | answered | 95 s | can't tell |
| 8.5 | L3 | answered | 117 s | can't tell; data doesn't overlap |
