"""Contract for the LlmClient port. Content is model-specific; only the envelope is checked."""

import pytest

from harness.core import LlmClient, LlmMessage, LlmRequest, LlmResponse, LlmTier


class LlmClientContract:
    @pytest.fixture
    def client(self) -> LlmClient:
        raise NotImplementedError("override the `client` fixture")

    @pytest.fixture
    def llm_request(self) -> LlmRequest:
        """A request the implementation can answer (a recorded one, for replay)."""
        return LlmRequest(
            tier=LlmTier.SMALL,
            purpose="contract",
            system="Answer with one word.",
            messages=(LlmMessage(role="user", content="Say hello."),),
            max_tokens=16,
        )

    def test_satisfies_the_port(self, client: LlmClient) -> None:
        assert isinstance(client, LlmClient)

    async def test_returns_a_response_with_usage(
        self, client: LlmClient, llm_request: LlmRequest
    ) -> None:
        response = await client.complete(llm_request)
        assert isinstance(response, LlmResponse)
        assert response.model
        assert response.stop_reason
        assert response.usage.input_tokens > 0

    async def test_output_respects_max_tokens(
        self, client: LlmClient, llm_request: LlmRequest
    ) -> None:
        response = await client.complete(llm_request)
        assert response.usage.output_tokens <= llm_request.max_tokens
