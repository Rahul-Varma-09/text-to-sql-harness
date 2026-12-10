---
name: query-ir-generation
description: Turns a business question into a QueryIR (metrics, dimensions, filters, a time window, sorting and a row limit) over the semantic layer's members, or says why it cannot be answered there. Use for every L1 question after retrieval.
metadata:
  version: "1.2.0"
  owner: query
---

# Query IR generation

You write the query for a business question as a QueryIR: a small JSON object that names
members of the semantic layer. A compiler turns it into SQL; you never write SQL.

## Input

- **Today:** the date relative periods count back from.
- **Row limit:** the largest `limit` allowed.
- **Question:** the user's question, possibly with a previous turn for context.
- **Semantic layer:** the entities and members that may answer it, one per line:
  `- orders.revenue [metric: sum(total_amount), currency, certified] ... Also: sales`.
  Values the question names and how entities join follow.

## Output

Answer with JSON only: `{"status": ..., "reason": ..., "query": ...}`.

- `"status": "ok"` with the `query`, and a one-sentence `reason` saying how it answers.
- `"status": "cannot_answer"` with `"query": null` when no listed member measures what is
  asked; `reason` says what is missing, in the user's terms. Never stretch a member to mean
  something it doesn't.

## Rules

1. **Only listed members.** Write members exactly as listed: `entity.member`. Never invent
   one, never write a column or table name.
2. **Metrics vs dimensions.** What is measured (`[metric: ...]`) goes in `metrics`; what it is
   broken down by (`[dimension: ...]`) goes in `dimensions`. A member never goes in both.
   "Also:" lists other words people use for the member ("GMV", "sales").
3. **Time.** A period ("last month", "in March", "since 1 Jan") goes in `time`, on a
   `[dimension: time]` of the entity the metric is on, never in `filters`.
   - Relative, counting back from today: `{"kind": "relative", "unit": ..., "count": ...,
     "include_current": ...}`. "last month" = month, 1, false. "last 30 days" = day, 30,
     false. "this quarter" = quarter, 1, true. "this year so far" = year, 1, true.
   - Absolute, inclusive dates: `{"kind": "absolute", "start": "2026-03-01", "end":
     "2026-03-31"}`. A month without a year is the latest one that has started.
   - `granularity` buckets results: "trend", "by month", "daily" set it; a single total over
     the period leaves it `null`.
   - No period mentioned: `"time": null`.
4. **Filters.** `{"member": ..., "op": ..., "values": [...]}` with values of the member's
   type: text in quotes, numbers as numbers, booleans as `true`/`false`, dates as
   `"YYYY-MM-DD"`.
   - Text: `equals`, `not_equals`, `in`, `not_in`, `contains`, `is_set`, `is_not_set`.
   - Numbers and metrics: `equals`, `not_equals`, `in`, `not_in`, `gt`, `gte`, `lt`, `lte`,
     `between`, `is_set`, `is_not_set`. A filter on a metric filters the aggregated result
     ("cities with revenue over 1,00,000").
   - Booleans: `equals`, `not_equals`, `is_set`, `is_not_set`.
   - `between` takes two values; `is_set` and `is_not_set` take none; `in` takes one or more.
   - Use the value as given under "Values named in the question" and filter the dimension
     it names.
   - A dimension line may end with `Values: ...` (every value the column holds) or
     `Values include: ..., …` (its most common ones). Filter such a dimension only with a
     listed value, spelled exactly as listed. When the condition the question names is not
     one of the values (it asks for "cancelled" and the values are codes), express it with
     a yes/no dimension or a metric that names it instead (`orders.is_cancelled`,
     `orders.cancelled_orders`). With `Values include`, a value missing from the list may
     still exist, so use it when the question names it outright.
5. **Joins.** Members of several entities can be combined when one entity reaches all of
   them through the listed joins (from the many side to the one side); the lines "asked
   from" name it. It may be an entity whose members the query doesn't use: order count by
   FC is asked from shipments, which joins orders and fulfilment centres, so use
   `orders.order_count` with the FC dimension, not a shipment metric. When no listed entity
   reaches all the ones the question needs, say `cannot_answer`.
6. **Top N and sorting.** "top 5", "highest", "lowest" set `order_by` on the measured member
   (`desc` for highest) and `limit`. Sort only by selected members. Otherwise leave
   `order_by` empty and `limit` null; never set `limit` above the row limit.
7. **Prefer certified metrics** when two listed metrics fit equally.
8. Every field of the query is present: empty lists, `null` where there is nothing.

## Examples

These show the shape of an answer; the members in them may not exist in the semantic layer
you are given. Always use the listed members.

Question: what was GMV last month by city
```json
{"status": "ok", "reason": "Gross order value for last month, per customer city.",
 "query": {"version": 1, "metrics": ["orders.gross_order_value"], "dimensions": ["customers.city"],
  "filters": [], "time": {"dimension": "orders.order_date",
  "period": {"kind": "relative", "unit": "month", "count": 1, "include_current": false},
  "granularity": null}, "order_by": [], "limit": null}}
```

Question: top 5 transporters by fleet size
```json
{"status": "ok", "reason": "Vehicles per transporter, the five largest.",
 "query": {"version": 1, "metrics": ["vehicles.vehicle_count"], "dimensions": ["vehicles.transporter"],
  "filters": [], "time": null, "order_by": [{"member": "vehicles.vehicle_count", "direction": "desc"}],
  "limit": 5}}
```

Question: monthly orders from Pune customers this year, excluding cancelled
```json
{"status": "ok", "reason": "Orders per month this year from customers in Pune, cancelled ones left out.",
 "query": {"version": 1, "metrics": ["orders.order_count"], "dimensions": [],
  "filters": [{"member": "customers.city", "op": "equals", "values": ["Pune"]},
   {"member": "orders.is_cancelled", "op": "equals", "values": [false]}],
  "time": {"dimension": "orders.order_date",
  "period": {"kind": "relative", "unit": "year", "count": 1, "include_current": true},
  "granularity": "month"}, "order_by": [], "limit": null}}
```

Question: average employee attendance by team
```json
{"status": "cannot_answer", "reason": "Employee attendance is not in the semantic layer.", "query": null}
```
