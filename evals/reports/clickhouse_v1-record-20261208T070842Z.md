# Eval: clickhouse_v1 (record)

Run 2026-12-08 07:08 to 07:29 UTC, engine clickhouse. 110 of 110 cases ran.

## Results

| Measure | Value |
|---|---|
| Accuracy | 93.6% (103/110) |
| Lane accuracy | 98.2% |
| Tokens per answer | 9,738 (median 10,720, p90 14,606) |
| Model calls per answer | 2.79 |
| Cost per answer | 0.001298 (total 0.1428) |
| Latency | p50 8,743 ms, p90 13,243 ms |
| Template fallbacks | 0 |

## Against the baseline

No baseline recorded yet: measure Architecture 1 on the same questions and fill in the baseline file (`EVAL_BASELINE_FILE`).

## By expected outcome

| Outcome | Correct |
|---|---|
| answered | 90/95 (94.7%) |
| cannot_answer | 0/2 (0.0%) |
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
| breakdown | 29/29 (100.0%) |
| cannot-answer | 0/2 (0.0%) |
| clarify | 3/3 (100.0%) |
| customers | 17/18 (94.4%) |
| day | 1/1 (100.0%) |
| fanout | 2/2 (100.0%) |
| filter | 14/15 (93.3%) |
| filtered-metric | 3/3 (100.0%) |
| follow-up | 1/6 (16.7%) |
| fulfilment-centres | 7/7 (100.0%) |
| guard | 2/2 (100.0%) |
| having | 1/1 (100.0%) |
| in | 1/1 (100.0%) |
| is-not-set | 2/2 (100.0%) |
| join | 18/19 (94.7%) |
| l2 | 2/2 (100.0%) |
| l3 | 2/2 (100.0%) |
| model | 1/1 (100.0%) |
| not-available | 4/4 (100.0%) |
| not-equals | 1/1 (100.0%) |
| null-group | 9/9 (100.0%) |
| orders | 43/45 (95.6%) |
| out-of-scope | 3/3 (100.0%) |
| refused | 3/3 (100.0%) |
| relative | 6/6 (100.0%) |
| shipments | 21/23 (91.3%) |
| synonym | 9/9 (100.0%) |
| time | 14/15 (93.3%) |
| top-n | 4/5 (80.0%) |
| total | 19/19 (100.0%) |
| trend | 8/8 (100.0%) |
| trips | 10/10 (100.0%) |
| two-dimensions | 2/2 (100.0%) |
| two-hops | 1/1 (100.0%) |
| two-metrics | 4/4 (100.0%) |
| value | 5/5 (100.0%) |
| vehicles | 10/11 (90.9%) |
| vocabulary | 6/6 (100.0%) |
| week | 1/1 (100.0%) |
| write-request | 1/1 (100.0%) |

## Cases not correct (7)

| Case | Question | Lane | Why |
|---|---|---|---|
| ch-090 | now by customer type | L0 (want L0) | ended failed, expected answered (retrieve: failed) |
| ch-092 | just for customers in Mumbai | L0 (want L0) | ended failed, expected answered (retrieve: failed) |
| ch-093 | what about Jaipur only? | L0 (want L0) | ended failed, expected answered (retrieve: failed) |
| ch-094 | and in April? | - (want L0) | earlier turn 'revenue in March 2026' wasn't answered |
| ch-095 | show only the top 3 | - (want L0) | earlier turn 'shipments by customer city' wasn't answered |
| ch-109 | What is the average employee attendance by team? | L1 (want L1) | ended failed, expected cannot_answer (retrieve: failed) |
| ch-110 | How many support tickets did we close last month? | L1 (want L1) | ended failed, expected cannot_answer (retrieve: failed) |
