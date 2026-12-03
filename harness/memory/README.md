# harness.memory

Conversation memory: an append-only event stream per session, the working set projected from
it, and IR deltas that turn follow-ups into changes to the previous query. The task-board
projection with live notifications comes in P6.9.

**Delivered in:** P3.9 (sessions, working set, deltas), P6.9 (task board)

## Public interface

Other modules import only `harness.memory` (names re-exported from `__init__.py`), never its
submodules.

- `SessionMemory(events, clock)`: `start(principal)`, `history(principal, limit)`, `feedback(...)`, `load(session_id, principal,
  upto_seq=)`, and a turn's steps `ask`, `decide`, `resolve`, `answer`, `fail`, each taking
  the current `WorkingSet` and returning the next.
- `WorkingSet`: `turns`, `open_turn`, `base` (what a follow-up changes), `last_seq`;
  `project(session_id, events)` and `apply(state, event)` build it.
- `IRDelta`, `merge(base, delta) -> MergeResult(ir, changes)`, `MergeError`.

## Sessions as event streams (P3.9)

Each conversation is the stream `session:<id>` in the `EventStore` port, on Postgres with
`META_DB_ADAPTER=postgres` (table `events`, migration `0005_events`; append-only by trigger)
or in memory.

| Event | Payload | Effect on the working set |
|---|---|---|
| `session.started` | `owner` | who may read and write the session |
| `question.asked` | `question` | opens turn *n* |
| `route.decided` | `turn`, `route`, `reason` | the lane (P3.2) |
| `ir.resolved` | `turn`, `ir`, `via` (`generated`/`merged`), `changes` | the query the turn settled on |
| `answer.given` | `turn`, `headline`, `rows`, `truncated`, `fallback`, `chart` | the turn is answered |
| `turn.failed` | `turn`, `stage`, `reason` | the turn failed at that stage |

**The working set** is a pure fold over the events: the state after event *n* is the fold of
events 0..*n*. `load(..., upto_seq=n)` replays a session as it stood at any point, which a
property test checks for every prefix of random conversations. Event types it doesn't know
are skipped, so later phases can add their own. The **base** that follow-ups build on is the
latest *answered* turn with a query; a failed turn never becomes the base.

**Rules:**
- *Ownership:* only the session's owner reads or writes it. An agent acts for the user named
  in `on_behalf_of`. Anyone else gets `AccessDeniedError`.
- *One turn at a time:* a step needs an open turn, and a new question needs the last turn
  closed (`TurnClosedError`).
- *Concurrency:* every append names the sequence number it builds on, so a writer holding a
  stale working set (two browser tabs) gets `ConcurrencyConflictError` instead of interleaving
  two turns.

## History (P4.3)

Each owner has a second stream, `history:<owner>`, with one `conversation.listed` event per
conversation (its id and first question), written when that first question is asked, so a
conversation nobody asked in never shows. `history(principal, limit)` reads it newest first
(at most `MAX_HISTORY`) and summarises each conversation from its own log
(`ConversationSummary`: title, started and last-asked times, turns, last question and
headline). An agent's history is the history of the user it acts for.

## Feedback (P4.4)

`feedback(session_id, principal, turn=, rating="up"|"down", correction="")` records the
owner's rating of a finished turn twice: a `feedback.given` event in the conversation's own
log (folded into `Turn.rating` / `Turn.correction`, the latest counts, so a reopened
conversation shows it), and one on the shared `feedback` stream with the question, route,
status, headline and query it rates. That stream is the runtime feedback later phases read
(review, eval curation) without opening every conversation. A correction is kept with a
`down` rating only; an open turn raises `TurnClosedError`, an unknown one `NotFoundError`.

## Follow-ups as deltas (P3.9)

A follow-up changes one or two parts of the previous query, and the rest carries over.
`IRDelta` names only the change; `merge` applies it the same way every time:

| Field | Follow-ups like | Effect |
|---|---|---|
| `replace_dimensions` | "now by vehicle type" | the breakdown, replaced |
| `add_dimensions` / `remove_dimensions` | "also by city" | breakdowns added or dropped |
| `replace_metrics`, `add_metrics` / `remove_metrics` | "just the count", "also revenue" | metrics |
| `set_filters` | "same for Pune", "only UPI" | a filter added, or replacing the one on the same member |
| `remove_filters` | "all cities" | every filter on those members dropped |
| `period` | "only last week", "for March" | new dates, same time dimension and bucket |
| `time` / `clear_time` | "by registration date instead", "for all time" | the window replaced or dropped |
| `granularity` / `clear_granularity` | "by month", "in total" | the bucket |
| `order_by`, `limit` / `clear_limit` | "top 5" | sort and row limit; sort keys no longer selected are dropped |

**Refusals:** contradictory deltas (`limit` with `clear_limit`, `replace_*` with `add_*`) are
refused when parsed. A merge that would leave an invalid query (no member, the time dimension
also a dimension, a member as both metric and dimension) raises `MergeError` with the reason.
`changes` lists what changed in words, and the turn's `ir.resolved` event stores it.

**Tests:**
- `tests/unit/memory/test_delta.py`: every kind of follow-up; properties (an empty delta
  changes nothing, a merge is valid or refused, add-then-remove restores the query); the delta
  skill's examples.
- `tests/unit/memory/test_session.py`: the fold and replay.
- `testkit/contracts/memory.py`: the session suite, run on the in-memory store (T2) and on
  Postgres (T3).
