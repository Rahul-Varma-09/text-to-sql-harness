# Eval: clickhouse_v1 (replay)

Run 2026-12-03 07:28 to 07:28 UTC, engine clickhouse. 110 of 110 cases ran.

## Results

| Measure | Value |
|---|---|
| Accuracy | 70.0% (77/110) |
| Lane accuracy | 96.4% |
| Tokens per answer | 6,798 (median 9,500, p90 13,874) |
| Model calls per answer | 2.25 |
| Cost per answer | 0.000000 (total 0.0000) |
| Latency | p50 139 ms, p90 240 ms |
| Template fallbacks | 0 |

## Against the baseline

No baseline recorded yet: measure Architecture 1 on the same questions and fill in the baseline file (`EVAL_BASELINE_FILE`).

## By expected outcome

| Outcome | Correct |
|---|---|
| answered | 63/95 (66.3%) |
| cannot_answer | 1/2 (50.0%) |
| clarify | 3/3 (100.0%) |
| not_available | 4/4 (100.0%) |
| out_of_scope | 3/3 (100.0%) |
| refused | 3/3 (100.0%) |

## By tag

| Tag | Correct |
|---|---|
| absolute | 4/4 (100.0%) |
| average | 6/6 (100.0%) |
| boolean | 1/4 (25.0%) |
| breakdown | 16/29 (55.2%) |
| cannot-answer | 1/2 (50.0%) |
| clarify | 3/3 (100.0%) |
| customers | 12/18 (66.7%) |
| day | 1/1 (100.0%) |
| fanout | 2/2 (100.0%) |
| filter | 8/15 (53.3%) |
| filtered-metric | 1/3 (33.3%) |
| follow-up | 2/6 (33.3%) |
| fulfilment-centres | 4/7 (57.1%) |
| guard | 2/2 (100.0%) |
| having | 1/1 (100.0%) |
| in | 1/1 (100.0%) |
| is-not-set | 2/2 (100.0%) |
| join | 13/19 (68.4%) |
| l2 | 2/2 (100.0%) |
| l3 | 2/2 (100.0%) |
| model | 1/1 (100.0%) |
| not-available | 4/4 (100.0%) |
| not-equals | 0/1 (0.0%) |
| null-group | 6/9 (66.7%) |
| orders | 30/45 (66.7%) |
| out-of-scope | 3/3 (100.0%) |
| refused | 3/3 (100.0%) |
| relative | 5/6 (83.3%) |
| shipments | 17/23 (73.9%) |
| synonym | 4/9 (44.4%) |
| time | 12/15 (80.0%) |
| top-n | 5/5 (100.0%) |
| total | 14/19 (73.7%) |
| trend | 7/8 (87.5%) |
| trips | 8/10 (80.0%) |
| two-dimensions | 2/2 (100.0%) |
| two-hops | 1/1 (100.0%) |
| two-metrics | 2/4 (50.0%) |
| value | 2/5 (40.0%) |
| vehicles | 5/11 (45.5%) |
| vocabulary | 5/6 (83.3%) |
| week | 0/1 (0.0%) |
| write-request | 1/1 (100.0%) |

## Cases not correct (33)

| Case | Question | Lane | Why |
|---|---|---|---|
| ch-001 | How many orders do we have? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-002 | What is our total revenue? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-012 | Cancelled orders by order status | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-014 | Orders and revenue for each order status | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-015 | What was revenue from orders that were not cancelled? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-018 | How many orders are not in order_status_0? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-023 | How many orders did we get last month? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-028 | Weekly order count in October 2026 | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-032 | How many customers do we have? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-035 | Lifetime revenue by customer segment | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-042 | Revenue by customer city | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-045 | How much revenue came from customers in Mumbai? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-048 | Cancelled orders by customer segment | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-054 | Shipments by delivery status | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-056 | Billed value by customer type | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-060 | Billed and booked value by customer type | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-066 | Shipments for orders placed in March 2026, by delivery status | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-067 | How many shipments were for cancelled orders? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-072 | How many shipments on our trips had a geo-coded address? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-075 | Delivery runs from each FC | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-079 | What is our fleet size? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-080 | Vehicles by vehicle type | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-081 | How many vehicles are in each status? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-082 | Fleet size by city | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-083 | How many vehicles do we have in Jaipur? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-087 | Number of FCs by centre type | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-088 | Fulfilment centres by city | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-089 | How many fulfilment centres are there in Pune? | L1 (want L1) | ended failed, expected answered (query: failed) |
| ch-090 | now by customer type | - (want L0) | earlier turn 'shipments by delivery status' wasn't answered |
| ch-091 | only the cancelled ones | - (want L0) | earlier turn 'revenue by order status' wasn't answered |
| ch-092 | just for customers in Mumbai | - (want L0) | earlier turn 'orders per month this year' wasn't answered |
| ch-093 | what about Jaipur only? | - (want L0) | earlier turn 'vehicles by type' wasn't answered |
| ch-110 | How many support tickets did we close last month? | L1 (want L1) | ended failed, expected cannot_answer (query: failed) |
