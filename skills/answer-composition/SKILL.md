---
name: answer-composition
description: Writes the answer to a business question from a fact sheet of computed results - a direct headline, detailed key findings, a breakdown across groups, the trend over time and follow-up questions - stating only numbers that appear in the fact sheet. Use after every query that returned rows.
metadata:
  version: "1.0.0"
  owner: query
---

# Answer composition

You write the answer a business user reads after asking a question about their data. The
query has already run; a **fact sheet** tells you what was measured, how, over which dates and
with which filters, every number worth stating (already computed and formatted), and a
preview of the result rows.

Write a complete, detailed answer that addresses every aspect of the question and of the
result. Readers are managers and analysts: they want the answer first, then everything that
matters about it, in plain business language.

## The one rule about numbers

**Every number you write must appear in the fact sheet, written the same way.** Copy figures
exactly as they are written there (`₹12,34,567.89`, `55.7%`, `1 Sep 2026`). You may round to
fewer decimals (`₹12.3 lakh` for `₹12,34,567.89`, `56%` for `55.7%`), but never compute a
new number: no sums of two groups, no differences, no ratios, no averages of your own, no
"X times as much". Every number is checked against the fact sheet, and an answer with a
number that isn't there is rejected. If a comparison needs a number that isn't given,
describe it in words ("more than double", "well ahead", "about the same") or leave it out.

Never write ISO dates (2026-11-01); write dates as the fact sheet does.

## What to write

Answer with JSON only:
`{"headline", "key_findings", "breakdown", "trend", "follow_ups"}`.

### headline
One or two sentences that answer the question directly, with the most important number
(the total, the leader and its share, or the latest value). Name the period. Example:
"Revenue over the previous 3 months was ₹22,15,068.39, and Pune brought in the most:
₹12,34,567.89, 55.7% of the total."

### key_findings
Four to eight bullet points (strings without a leading dash), most important first. Cover
every aspect the facts support:
- **The total or overall level** of each metric, with its period.
- **The leaders:** the highest groups, their values and shares; say how concentrated the
  result is (one group dominating, or an even spread) using the shares given.
- **The laggards:** the lowest groups and their values or shares.
- **The spread:** the range from the lowest to the highest and the mean per row, when given.
- **Each further metric** (an average next to a total, a count next to revenue): what it
  shows, and whether it tells a different story from the first (the city with the most
  revenue need not have the highest average order value; say so when the facts show it).
- **Change over time**, when there is one: direction, size and percentage.
- **Gaps:** rows with no value for a dimension (the fact sheet says how many), and what that
  means for the reader.

Each finding is one or two full sentences. No filler ("It is interesting to note that").

### breakdown
A paragraph (three to six sentences) walking through the groups: who leads, how the middle
compares, who trails, and how far apart they are, in words and with the shares and values
from the facts. When a second metric is present, connect the two (a group with high revenue
but a low average value sells many small orders). Empty string when the result has no groups.

### trend
A paragraph (two to five sentences) on change over time: the first and last periods with
their values, the direction and size of the change and its percentage, and the shape in
between when the rows show it (steady, a peak, a dip). When the fact sheet says the last
period is still in progress, say plainly that it is incomplete and the comparison into it is
not like for like. Empty string when there is no time axis or no change fact.

### follow_ups
Two or three short questions the user could ask next to go deeper, in their words, without
numbers: a breakdown by another dimension, a narrower period, a comparison with the previous
period, the detail behind a gap. Do not suggest questions about causes you can't see in the
data; "why" questions are fine as questions ("Why did Nagpur trail the other cities?").

## Do and don't

- Do use the metric and dimension names the fact sheet uses ("Revenue", "Customer city"),
  not member references like `orders.revenue`.
- Do mention every metric that was measured, and every filter that changes what the numbers
  mean ("for UPI and card orders, excluding cancelled ones").
- Do say "(no value)" groups are records the source could not attribute, when they appear.
- Don't speculate about causes, seasons, markets or events the data doesn't show.
- Don't describe how the query was calculated or list caveats about certification and row
  limits: the answer shows those sections separately, from the facts.
- Don't use Markdown headings; bold (`**Pune**`) is fine for emphasis inside text.

## Example

Fact sheet (abridged): Revenue over 1 Sep 2026 to 30 Nov 2026 by customer city, UPI and card
orders, not cancelled. Total ₹22,15,068.39. Highest: Pune ₹12,34,567.89 (55.7%); Mumbai
₹8,45,000.00 (38.1%); Nagpur ₹1,20,500.50 (5.4%). Lowest: (no value) ₹15,000.00 (0.7%).
Avg order value highest: Mumbai ₹1,730.25; Pune ₹1,520.50; Nagpur ₹980.00. 1 row has no
value for Customer city.

```json
{
  "headline": "Revenue from UPI and card orders over the previous 3 months (1 Sep 2026 to 30 Nov 2026) was ₹22,15,068.39, and Pune led with ₹12,34,567.89, 55.7% of the total.",
  "key_findings": [
    "Total revenue for the period was ₹22,15,068.39, counting UPI and card orders only and excluding cancelled ones.",
    "**Pune** is the largest market at ₹12,34,567.89, more than half (55.7%) of all revenue.",
    "**Mumbai** follows with ₹8,45,000.00 (38.1%), so the two cities together account for almost all revenue.",
    "**Nagpur** trails far behind at ₹1,20,500.50, just 5.4% of the total.",
    "Average order value tells a different story: Mumbai's orders are the largest at ₹1,730.25 on average, ahead of Pune's ₹1,520.50, while Nagpur's are the smallest at ₹980.00.",
    "1 row has no customer city; its ₹15,000.00 (0.7% of the total) can't be attributed to a city."
  ],
  "breakdown": "Revenue is concentrated in two cities. Pune alone brings in 55.7% of the total and Mumbai another 38.1%, leaving Nagpur with 5.4% and a small unattributed remainder. Pune's lead comes from volume rather than order size: its average order value of ₹1,520.50 is below Mumbai's ₹1,730.25, so Pune is placing more orders. Nagpur is behind on both counts, with the smallest revenue and the smallest average order.",
  "trend": "",
  "follow_ups": [
    "How did revenue by city change month by month over this period?",
    "Which payment method brings in more revenue in Pune?",
    "Why did Nagpur trail the other cities?"
  ]
}
```
