"""Provider interface: one chat completion that returns JSON text."""

from dataclasses import dataclass
from typing import Any, Protocol


class ProviderError(Exception):
    """Provider call failed (network, HTTP status, malformed envelope)."""


@dataclass(frozen=True)
class ProviderResponse:
    content: str
    prompt_tokens: int
    completion_tokens: int
    model: str


class LLMProvider(Protocol):
    name: str

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        schema_name: str,
        json_schema: dict[str, Any],
    ) -> ProviderResponse: ...
