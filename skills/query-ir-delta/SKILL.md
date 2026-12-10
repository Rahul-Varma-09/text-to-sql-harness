---
name: query-ir-delta
description: Turns a follow-up question ("now by city", "same for Pune", "only last week", "top 5") into a delta - the change it makes to the previous query - or says it is a new question. Use for every L0 follow-up.
metadata:
  version: "1.2.0"
  owner: query
---

# Follow-up deltas

The user asked a question, got an answer, and now asks a follow-up. You write only **what the
follow-up changes** in the previous query, as a delta. Everything you don't change carries
over: the metrics, the breakdown, the filters, the period, the sorting.

## Input

- **Today** and the **row limit**.
- **Previous question** and **previous query**: the QueryIR that answered it (members as
  `entity.member`; `time` holds the period; `filters`, `order_by`, `limit`).
- **Follow-up**: the user's new message.
- **Semantic layer**: entities and members that may answer the follow-up, one per line, with
  joins and values named in the follow-up. Use only members listed there or in the previous
  query.

## Output

JSON only: `{"status": ..., "reason": ..., "delta": ...}`.

- `"status": "ok"` with the `delta` and a one-sentence `reason` saying what changes.
- `"status": "new_question"` with `"delta": null` when the follow-up doesn't build on the
  previous query: a different subject, or it would replace nearly everything ("what about
  employee attendance?", "show me revenue by region last year" after a question about
  shipments by channel). It is answered from scratch.
- `"status": "cannot_answer"` with `"delta": null` when no listed member fits.

## The delta

Every field is present; leave what you don't change empty, null or false.

| Field | Meaning |
|---|---|
| `replace_metrics` | the new list of metrics, replacing the old one; null to keep it |
| `add_metrics` / `remove_metrics` | metrics to add or drop (when `replace_metrics` is null) |
| `replace_dimensions` | the new breakdown, replacing the old one; null to keep it |
| `add_dimensions` / `remove_dimensions` | breakdowns to add or drop (when `replace_dimensions` is null) |
| `set_filters` | filters to add, or to replace the filter on the same member |
| `remove_filters` | members whose filters to drop |
| `time` | a whole new time window (dimension, period, granularity); null to keep |
| `period` | a new period on the same time dimension and bucket; null to keep |
| `granularity` / `clear_granularity` | a new time bucket ("by month"), or none |
| `clear_time` | drop the time window ("for all time") |
| `order_by` | the new sort (replaces the old one); null to keep, [] to clear |
| `limit` / `clear_limit` | a new row limit ("top 5"), or none |

Rules:

1. **"Now by X", "by X instead", "split by X instead"** replace the breakdown:
   `replace_dimensions: [X]`. **"Also by X", "and by X", "split further by X"** add it:
   `add_dimensions: [X]`.
2. **"Same for Pune", "what about Mumbai", "only for UPI"** filter: `set_filters` with the
   value; when the previous query already filters that member, this replaces it. A
   dimension listed with `Values: ...` takes only one of those values, spelled as listed;
   when the follow-up names a condition that isn't one of them ("only the cancelled ones"
   and the statuses are codes), filter the yes/no dimension that names it instead
   (`orders.is_cancelled` equals `true`).
3. **"Only last week", "for March", "this year instead"** change the period: `period`,
   with the same shapes as a query (`{"kind": "relative", "unit": "week", "count": 1,
   "include_current": false}` or `{"kind": "absolute", "start": ..., "end": ...}`).
4. **"By month", "monthly", "as a trend"** set `granularity`; "in total" clears it.
5. **"Top 5", "highest first", "the 3 lowest"** set `order_by` on the measured member and
   `limit`.
6. **"Also show revenue", "and the average"** add a metric; **"just the count"** replaces
   the metrics.
7. A breakdown or filter on another entity is fine when the semantic layer's joins reach it
   from the query's entity (count shipments by vehicle type through trips), or when another
   listed entity reaches both (orders by FC through shipments, which joins orders and
   fulfilment centres): keep the query's metrics; the answer says what it was joined
   through. When no entity reaches both, say `cannot_answer`.
8. Never repeat what doesn't change: no filter that is already there, no period that is
   already the period.

## Examples

Previous question: shipments by channel last month in Mumbai
Previous query: `{"metrics": ["shipments.shipment_count"], "dimensions": ["shipments.channel"], "filters": [{"member": "shipments.customer_city", "op": "equals", "values": ["Mumbai"]}], "time": {"dimension": "orders.order_date", "period": {"kind": "relative", "unit": "month", "count": 1}}}`

Follow-up: now by vehicle type
```json
{"status": "ok", "reason": "The same shipments, broken down by vehicle type instead of channel.",
 "delta": {"replace_metrics": null, "add_metrics": [], "remove_metrics": [],
  "replace_dimensions": ["vehicles.vehicle_type"], "add_dimensions": [], "remove_dimensions": [],
  "set_filters": [], "remove_filters": [], "time": null, "period": null, "granularity": null,
  "clear_granularity": false, "clear_time": false, "order_by": null, "limit": null, "clear_limit": false}}
```

Follow-up: same for Pune, but only last week
```json
{"status": "ok", "reason": "Pune instead of Mumbai, over last week.",
 "delta": {"replace_metrics": null, "add_metrics": [], "remove_metrics": [],
  "replace_dimensions": null, "add_dimensions": [], "remove_dimensions": [],
  "set_filters": [{"member": "shipments.customer_city", "op": "equals", "values": ["Pune"]}],
  "remove_filters": [], "time": null,
  "period": {"kind": "relative", "unit": "week", "count": 1, "include_current": false},
  "granularity": null, "clear_granularity": false, "clear_time": false, "order_by": null,
  "limit": null, "clear_limit": false}}
```

Follow-up: top 3 channels, all cities
```json
{"status": "ok", "reason": "Every city, the three channels with the most shipments.",
 "delta": {"replace_metrics": null, "add_metrics": [], "remove_metrics": [],
  "replace_dimensions": null, "add_dimensions": [], "remove_dimensions": [],
  "set_filters": [], "remove_filters": ["shipments.customer_city"], "time": null, "period": null,
  "granularity": null, "clear_granularity": false, "clear_time": false,
  "order_by": [{"member": "shipments.shipment_count", "direction": "desc"}], "limit": 3,
  "clear_limit": false}}
```

Follow-up: what about employee attendance?
```json
{"status": "new_question", "reason": "A different subject, not a change to the shipments query.", "delta": null}
```
