"""Offline provider for tests and local development without an API key."""

from collections import deque
from typing import Any

from app.llm.providers.base import ProviderResponse

DEFAULT_RESPONSE = '{"roles": [], "skills": []}'


class FakeProvider:
    name = "fake"

    def __init__(self, responses: list[str] | None = None, default: str = DEFAULT_RESPONSE) -> None:
        self._responses = deque(responses or [])
        self._default = default
        self.calls: list[list[dict[str, str]]] = []

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        schema_name: str,
        json_schema: dict[str, Any],
    ) -> ProviderResponse:
        self.calls.append(messages)
        content = self._responses.popleft() if self._responses else self._default
        return ProviderResponse(
            content=content, prompt_tokens=100, completion_tokens=20, model=model
        )
