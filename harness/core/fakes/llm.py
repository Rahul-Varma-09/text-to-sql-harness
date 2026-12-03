"""Scripted LlmClient: canned responses per pipeline stage (``LlmRequest.purpose``)."""

from collections.abc import Callable, Mapping

from harness.core.ports.llm import LlmRequest, LlmResponse, LlmUsage

Responder = str | Callable[[LlmRequest], str]


def _tokens(text: str) -> int:
    """Deterministic stand-in for a tokenizer: whitespace-separated words."""
    return len(text.split())


class FakeLlmClient:
    """Answers from ``responses[request.purpose]``; an unscripted purpose is an error.

    Every request is kept in ``calls`` so tests can assert what was asked and how often.
    """

    def __init__(self, responses: Mapping[str, Responder], *, model: str = "fake-llm") -> None:
        self._responses = dict(responses)
        self._model = model
        self.calls: list[LlmRequest] = []

    async def complete(self, request: LlmRequest) -> LlmResponse:
        self.calls.append(request)
        try:
            responder = self._responses[request.purpose]
        except KeyError:
            raise LookupError(f"no fake response for purpose {request.purpose!r}") from None
        text = responder(request) if callable(responder) else responder
        stop_reason = "end_turn"
        for stop in request.stop:
            if stop in text:
                text, stop_reason = text[: text.index(stop)], "stop_sequence"
        words = text.split()
        if len(words) > request.max_tokens:
            text, stop_reason = " ".join(words[: request.max_tokens]), "max_tokens"
        prompt = " ".join([request.system, *(m.content for m in request.messages)])
        return LlmResponse(
            text=text,
            model=self._model,
            usage=LlmUsage(input_tokens=max(1, _tokens(prompt)), output_tokens=_tokens(text)),
            stop_reason=stop_reason,
        )
