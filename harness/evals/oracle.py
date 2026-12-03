"""The oracle model (P3.12): scripted answers from the golden set itself, the ones a perfect
model would give: the expected route, the case's query or follow-up delta, and an answer
without numbers. Running the golden set on the oracle checks everything except the model's
judgment at no cost: retrieval, planning, Cube, the validator, execution, scoring, and that
each case's hand-written reference SQL agrees with what the semantic layer computes.

Questions are matched after the input guard's cleaning, as the model receives them."""

import json
import re
from collections.abc import Callable, Mapping
from typing import Final

from harness.core import LlmRequest, QueryIR
from harness.evals.golden import GoldenCase, GoldenSet
from harness.query import Route
from harness.query import clean_question as clean

_QUESTION = re.compile(r"^Question: (.*)$", re.MULTILINE)
_FOLLOW_UP = re.compile(r"^Follow-up: (.*)$", re.MULTILINE)

ANSWER: Final = json.dumps(
    {
        "headline": "Here is the answer to your question.",
        "key_findings": ["The table below has every group.", "The chart shows how they compare."],
        "breakdown": "",
        "trend": "",
        "follow_ups": ["How does this compare with the previous period?"],
    }
)


class OracleMiss(LookupError):  # noqa: N818 - a lookup, named for what it is
    """A question the golden set doesn't contain reached the oracle."""


def oracle_responders(golden: GoldenSet) -> Mapping[str, Callable[[LlmRequest], str]]:
    cases: dict[str, GoldenCase] = {clean(c.question): c for c in golden.cases}
    priors: dict[str, QueryIR] = {clean(t.question): t.ir for c in golden.cases for t in c.before}

    def lookup(question: str) -> GoldenCase | QueryIR:
        if question in cases:
            return cases[question]
        if question in priors:
            return priors[question]
        raise OracleMiss(f"the golden set has no question {question!r}")

    def router(request: LlmRequest) -> str:
        question = str(json.loads(request.messages[0].content)["message"])
        found = lookup(question)
        if isinstance(found, QueryIR):
            route, clarification, injection = Route.L1.value, "", False
        elif found.outcome == "refused":
            route, clarification, injection = Route.L1.value, "", True
        elif found.outcome == "out_of_scope":
            route, clarification, injection = Route.OUT_OF_SCOPE.value, "", False
        elif found.outcome == "clarify":
            route, clarification, injection = Route.CLARIFY.value, found.clarification, False
        else:
            route, clarification, injection = found.lane.value, "", False
        return json.dumps(
            {
                "route": route,
                "reason": "the golden route",
                "clarification": clarification,
                "injection": injection,
            }
        )

    def ir_generation(request: LlmRequest) -> str:
        match = _QUESTION.search(request.messages[0].content)
        if match is None:
            raise OracleMiss("an IR generation prompt without a question line")
        found = lookup(match.group(1).strip())
        if isinstance(found, QueryIR):
            ir: QueryIR | None = found
        elif found.outcome == "cannot_answer":
            return json.dumps(
                {"status": "cannot_answer", "reason": found.note or "Not modelled.", "query": None}
            )
        else:
            ir = found.ir
        if ir is None:
            raise OracleMiss(f"no query for {found!r}")
        return json.dumps(
            {"status": "ok", "reason": "the golden query", "query": ir.model_dump(mode="json")}
        )

    def ir_delta(request: LlmRequest) -> str:
        match = _FOLLOW_UP.search(request.messages[0].content)
        if match is None:
            raise OracleMiss("a delta prompt without a follow-up line")
        found = lookup(match.group(1).strip())
        if isinstance(found, QueryIR) or found.delta is None:
            raise OracleMiss(f"no delta for {match.group(1)!r}")
        delta = found.delta.model_dump(mode="json")
        return json.dumps({"status": "ok", "reason": "the golden delta", "delta": delta})

    return {
        "router": router,
        "ir_generation": ir_generation,
        "ir_delta": ir_delta,
        "answer_composition": lambda _: ANSWER,
    }
