# Eval: clickhouse_v1 (record)

Run 2026-12-09 06:00 to 06:15 UTC, engine clickhouse. 110 of 110 cases ran.

## Results

| Measure | Value |
|---|---|
| Accuracy | 86.4% (95/110) |
| Lane accuracy | 100.0% |
| Tokens per answer | 10,478 (median 10,780, p90 15,059) |
| Model calls per answer | 2.94 |
| Cost per answer | 0.001399 (total 0.1539) |
| Latency | p50 7,721 ms, p90 11,703 ms |
| Template fallbacks | 0 |

## Against the baseline

No baseline recorded yet: measure Architecture 1 on the same questions and fill in the baseline file (`EVAL_BASELINE_FILE`).

## By expected outcome

| Outcome | Correct |
|---|---|
| answered | 80/95 (84.2%) |
| cannot_answer | 2/2 (100.0%) |
| clarify | 3/3 (100.0%) |
| not_available | 4/4 (100.0%) |
| out_of_scope | 3/3 (100.0%) |
| refused | 3/3 (100.0%) |

## By tag

| Tag | Correct |
|---|---|
| absolute | 2/4 (50.0%) |
| average | 5/6 (83.3%) |
| boolean | 4/4 (100.0%) |
| breakdown | 29/29 (100.0%) |
| cannot-answer | 2/2 (100.0%) |
| clarify | 3/3 (100.0%) |
| customers | 14/18 (77.8%) |
| day | 0/1 (0.0%) |
| fanout | 2/2 (100.0%) |
| filter | 14/15 (93.3%) |
| filtered-metric | 3/3 (100.0%) |
| follow-up | 4/6 (66.7%) |
| fulfilment-centres | 7/7 (100.0%) |
| guard | 2/2 (100.0%) |
| having | 1/1 (100.0%) |
| in | 1/1 (100.0%) |
| is-not-set | 2/2 (100.0%) |
| join | 15/19 (78.9%) |
| l2 | 2/2 (100.0%) |
| l3 | 2/2 (100.0%) |
| model | 1/1 (100.0%) |
| not-available | 4/4 (100.0%) |
| not-equals | 1/1 (100.0%) |
| null-group | 9/9 (100.0%) |
| orders | 31/45 (68.9%) |
| out-of-scope | 3/3 (100.0%) |
| refused | 3/3 (100.0%) |
| relative | 0/6 (0.0%) |
| shipments | 22/23 (95.7%) |
| synonym | 9/9 (100.0%) |
| time | 2/15 (13.3%) |
| top-n | 5/5 (100.0%) |
| total | 19/19 (100.0%) |
| trend | 0/8 (0.0%) |
| trips | 10/10 (100.0%) |
| two-dimensions | 2/2 (100.0%) |
| two-hops | 1/1 (100.0%) |
| two-metrics | 4/4 (100.0%) |
| value | 4/5 (80.0%) |
| vehicles | 11/11 (100.0%) |
| vocabulary | 6/6 (100.0%) |
| week | 0/1 (0.0%) |
| write-request | 1/1 (100.0%) |

## Cases not correct (15)

| Case | Question | Lane | Why |
|---|---|---|---|
| ch-022 | What was revenue in March 2026? | L1 (want L1) | first differing row: got [534336.86], expected [510186.27] |
| ch-023 | How many orders did we get last month? | L1 (want L1) | first differing row: got [16.0], expected [17.0] |
| ch-024 | Revenue over the last 3 months | L1 (want L1) | first differing row: got [1335445.92], expected [1373373.04] |
| ch-025 | Orders per month this year | L1 (want L1) | first differing row: got ['2026-02-01', 24.0], expected ['2026-02-01', 23.0] |
| ch-026 | Monthly revenue in the first quarter of 2026 | L1 (want L1) | first differing row: got ['2026-02-01', 607955.83], expected ['2026-02-01', 605977.01] |
| ch-027 | Orders per quarter this year | L1 (want L1) | first differing row: got ['2026-01-01', 57.0], expected ['2026-01-01', 56.0] |
| ch-028 | Weekly order count in October 2026 | L1 (want L1) | first differing row: got ['2026-09-28', 5.0], expected ['2026-09-28', 6.0] |
| ch-029 | Daily orders in the first week of November 2026 | L1 (want L1) | 3 rows, expected 4 |
| ch-031 | Average order value per month this year | L1 (want L1) | first differing row: got ['2026-02-01', 25331.4929], expected ['2026-02-01', 26346.8265] |
| ch-040 | New customer registrations per month this year | L1 (want L1) | first differing row: got ['2026-05-01', 13.0], expected ['2026-05-01', 12.0] |
| ch-045 | How much revenue came from customers in Mumbai? | L1 (want L1) | first differing row: got [422193.02], expected [456972.03] |
| ch-046 | Monthly revenue from Bengaluru customers this year | L1 (want L1) | first differing row: got ['2026-09-01', 51598.71], expected ['2026-09-01', 41968.02] |
| ch-066 | Shipments for orders placed in March 2026, by delivery status | L1 (want L1) | ended cannot_answer, expected answered |
| ch-092 | just for customers in Mumbai | L0 (want L0) | first differing row: got ['2026-02-01', 6.0], expected ['2026-02-01', 5.0] |
| ch-094 | and in April? | L0 (want L0) | first differing row: got [245591.29], expected [271720.7] |
