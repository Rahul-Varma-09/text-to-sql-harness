# harness.insights

Finding store and ranking, invariant rules, anomaly detection, contribution analysis, growth detectors, evidence re-validation, Laya verdicts, narration and approved delivery.

**Delivered in:** P7.1 (findings, store, ranking); P7.2–P7.11 to come

## Public interface

Other modules import only `harness.insights` (names re-exported from `__init__.py`), never its submodules.

- `InsightsService(store, audit, clock, currency=, half_life_h=)` (`Container.insights`):
  `record(finding)`, `inbox(query) -> FindingPage`, `get(id)`, `accept(id, by, note)`,
  `dismiss(id, by, note)`.

The models and the store port live in `harness.core`: `Finding` (with `Evidence`, `Impact`,
`Verdict`, `Disposition`), `FindingQuery`, `FindingPage`, `FindingStore`, and the ranking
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

## Audit

`insights.finding.detected` / `seen_again` (actor `detector:<name>`, with kind, domain,
times seen, confidence, impact) and `accepted` / `dismissed` (actor the person, note, and
Laya's verdict beside it: the pairs the agreement eval reads).

## Tests

- `testkit/contracts/findings.py` (`FindingStoreContract`): in memory (T2) and on Postgres
  (T3): first and later sightings, exact amounts, identity, the ranking order (checked
  against `rank_key`), time, every filter, paging, dispositions, unknown ids.
- `tests/unit/insights/test_findings.py` (T1): fingerprints, status and disposition,
  freshness and score, money before no money, a property test that the order is total, input-
  order-free and unchanged by time, and the service (audit, currency, the clock, labels).
