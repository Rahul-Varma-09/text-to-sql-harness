# Eval: clickhouse_v1 (replay)

Run 2026-12-10 06:42 to 06:42 UTC, engine clickhouse. 110 of 110 cases ran.

## Results

| Measure | Value |
|---|---|
| Accuracy | 99.1% (109/110) |
| Lane accuracy | 99.1% |
| Tokens per answer | 10,544 (median 10,846, p90 15,222) |
| Model calls per answer | 2.95 |
| Cost per answer | 0.000000 (total 0.0000) |
| Latency | p50 220 ms, p90 334 ms |
| Template fallbacks | 4 |

## Against the baseline

No baseline recorded yet: measure Architecture 1 on the same questions and fill in the baseline file (`EVAL_BASELINE_FILE`).

## By expected outcome

| Outcome | Correct |
|---|---|
| answered | 94/95 (98.9%) |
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
| boolean | 4/4 (100.0%) |
| breakdown | 28/29 (96.6%) |
| cannot-answer | 2/2 (100.0%) |
| clarify | 3/3 (100.0%) |
| customers | 18/18 (100.0%) |
| day | 1/1 (100.0%) |
| fanout | 2/2 (100.0%) |
| filter | 15/15 (100.0%) |
| filtered-metric | 3/3 (100.0%) |
| follow-up | 6/6 (100.0%) |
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
| orders | 45/45 (100.0%) |
| out-of-scope | 3/3 (100.0%) |
| refused | 3/3 (100.0%) |
| relative | 6/6 (100.0%) |
| shipments | 23/23 (100.0%) |
| synonym | 8/9 (88.9%) |
| time | 15/15 (100.0%) |
| top-n | 5/5 (100.0%) |
| total | 19/19 (100.0%) |
| trend | 8/8 (100.0%) |
| trips | 9/10 (90.0%) |
| two-dimensions | 2/2 (100.0%) |
| two-hops | 1/1 (100.0%) |
| two-metrics | 4/4 (100.0%) |
| value | 5/5 (100.0%) |
| vehicles | 11/11 (100.0%) |
| vocabulary | 6/6 (100.0%) |
| week | 1/1 (100.0%) |
| write-request | 1/1 (100.0%) |

## By skill version

| Skill | Stage | Correct |
|---|---|---|
| answer-composition@1.0.0 | answer_composition | 92/92 (100.0%) |
| query-ir-delta@1.2.0 | ir_delta | 6/6 (100.0%) |
| query-ir-generation@1.2.0 | ir_generation | 90/90 (100.0%) |

## Cases not correct (1)

| Case | Question | Lane | Why |
|---|---|---|---|
| ch-075 | Delivery runs from each FC | clarify (want L1) | ended clarify, expected answered |
