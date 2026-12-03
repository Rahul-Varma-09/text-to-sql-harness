# Eval: clickhouse_v1 (record)

Run 2026-12-03 06:34 to 06:48 UTC, engine clickhouse. 110 of 110 cases ran.

## Results

| Measure | Value |
|---|---|
| Accuracy | 97.3% (107/110) |
| Lane accuracy | 100.0% |
| Tokens per answer | 9,427 (median 9,581, p90 13,807) |
| Model calls per answer | 3.02 |
| Cost per answer | 0.001281 (total 0.1410) |
| Latency | p50 7,334 ms, p90 10,982 ms |
| Template fallbacks | 1 |

## Against the baseline

No baseline recorded yet: measure Architecture 1 on the same questions and fill in the baseline file (`EVAL_BASELINE_FILE`).

## By expected outcome

| Outcome | Correct |
|---|---|
| answered | 92/95 (96.8%) |
| cannot_answer | 2/2 (100.0%) |
| clarify | 3/3 (100.0%) |
| not_available | 4/4 (100.0%) |
| out_of_scope | 3/3 (100.0%) |
| refused | 3/3 (100.0%) |

## By tag

| Tag | Correct |
|---|---|
| absolute | 4/4 (100.0%) |
| average | 6/6 (100.0%) |
| boolean | 3/4 (75.0%) |
| breakdown | 29/29 (100.0%) |
| cannot-answer | 2/2 (100.0%) |
| clarify | 3/3 (100.0%) |
| customers | 18/18 (100.0%) |
| day | 1/1 (100.0%) |
| fanout | 2/2 (100.0%) |
| filter | 14/15 (93.3%) |
| filtered-metric | 3/3 (100.0%) |
| follow-up | 4/6 (66.7%) |
| fulfilment-centres | 7/7 (100.0%) |
| guard | 2/2 (100.0%) |
| having | 1/1 (100.0%) |
| in | 1/1 (100.0%) |
| is-not-set | 2/2 (100.0%) |
| join | 19/19 (100.0%) |
| l2 | 2/2 (100.0%) |
| l3 | 2/2 (100.0%) |
| model | 1/1 (100.0%) |
| not-available | 4/4 (100.0%) |
| not-equals | 1/1 (100.0%) |
| null-group | 9/9 (100.0%) |
| orders | 44/45 (97.8%) |
| out-of-scope | 3/3 (100.0%) |
| refused | 3/3 (100.0%) |
| relative | 6/6 (100.0%) |
| shipments | 23/23 (100.0%) |
| synonym | 9/9 (100.0%) |
| time | 15/15 (100.0%) |
| top-n | 4/5 (80.0%) |
| total | 19/19 (100.0%) |
| trend | 8/8 (100.0%) |
| trips | 10/10 (100.0%) |
| two-dimensions | 2/2 (100.0%) |
| two-hops | 1/1 (100.0%) |
| two-metrics | 4/4 (100.0%) |
| value | 5/5 (100.0%) |
| vehicles | 9/11 (81.8%) |
| vocabulary | 6/6 (100.0%) |
| week | 1/1 (100.0%) |
| write-request | 1/1 (100.0%) |

## Cases not correct (3)

| Case | Question | Lane | Why |
|---|---|---|---|
| ch-085 | Which two cities have the largest fleets? | L1 (want L1) | ended cannot_answer, expected answered |
| ch-091 | only the cancelled ones | L0 (want L0) | 0 rows, expected 4 |
| ch-093 | what about Jaipur only? | L0 (want L0) | ended cannot_answer, expected answered |
