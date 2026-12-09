# Eval: clickhouse_v1 (record)

Run 2026-12-09 06:18 to 06:21 UTC, engine clickhouse. 16 of 110 cases ran; 94 skipped (STOPPED: the model stopped answering; not a measurement).

## Results

| Measure | Value |
|---|---|
| Accuracy | 75.0% (12/16) |
| Lane accuracy | 100.0% |
| Tokens per answer | 9,496 (median 10,538, p90 14,750) |
| Model calls per answer | 2.75 |
| Cost per answer | 0.001184 (total 0.0189) |
| Latency | p50 7,700 ms, p90 13,017 ms |
| Template fallbacks | 0 |

## Against the baseline

No baseline recorded yet: measure Architecture 1 on the same questions and fill in the baseline file (`EVAL_BASELINE_FILE`).

## By expected outcome

| Outcome | Correct |
|---|---|
| answered | 12/16 (75.0%) |

## By tag

| Tag | Correct |
|---|---|
| average | 3/3 (100.0%) |
| boolean | 0/2 (0.0%) |
| breakdown | 4/6 (66.7%) |
| filter | 0/2 (0.0%) |
| filtered-metric | 2/2 (100.0%) |
| orders | 12/16 (75.0%) |
| synonym | 2/2 (100.0%) |
| total | 8/8 (100.0%) |
| two-metrics | 1/3 (33.3%) |
| vocabulary | 2/3 (66.7%) |

## Cases not correct (4)

| Case | Question | Lane | Why |
|---|---|---|---|
| ch-013 | GMV and discounts by order status | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-014 | Orders and revenue for each order status | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-015 | What was revenue from orders that were not cancelled? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-016 | How much revenue came from cancelled orders? | L1 (want L1) | ended failed, expected answered (query: failed) |
