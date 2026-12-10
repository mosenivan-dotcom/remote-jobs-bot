"""Groq provider via its OpenAI-compatible Chat Completions API (plain httpx, no SDK)."""

import asyncio
import logging
from typing import Any

import httpx

from app.llm.providers.base import ProviderError, ProviderResponse

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 4
MAX_WAIT_SECONDS = 30.0
RETRY_STATUSES = {429, 500, 502, 503, 504}
# Statuses that reject the request itself (e.g. too long, refused content), not the service.
INPUT_REJECTED_STATUSES = {400, 413, 422}


def _retry_after(response: httpx.Response, attempt: int) -> float:
    header = response.headers.get("retry-after")
    try:
        wait = float(header) if header is not None else 2.0**attempt
    except ValueError:
        wait = 2.0**attempt
    return min(max(wait, 0.5), MAX_WAIT_SECONDS)


class GroqProvider:
    name = "groq"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        timeout: float,
        reasoning_effort: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client = client or httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        self._reasoning_effort = reasoning_effort

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        schema_name: str,
        json_schema: dict[str, Any],
    ) -> ProviderResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 0,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": json_schema, "strict": False},
            },
        }
        if self._reasoning_effort:
            payload["reasoning_effort"] = self._reasoning_effort

        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = await self._client.post("/chat/completions", json=payload)
            except httpx.HTTPError as exc:
                raise ProviderError(f"groq request failed: {type(exc).__name__}") from exc
            if response.status_code in RETRY_STATUSES and attempt < MAX_ATTEMPTS:
                wait = _retry_after(response, attempt)
                logger.warning("groq status %s, retry in %.1fs", response.status_code, wait)
                await asyncio.sleep(wait)
                continue
            failed = self._failed_generation(response)
            if failed is not None:
                # Groq rejected an answer that broke the schema: hand it to the client,
                # whose own validation retries once with the errors.
                return ProviderResponse(
                    content=failed, prompt_tokens=0, completion_tokens=0, model=model
                )
            if response.status_code != httpx.codes.OK:
                # The body may echo the prompt, so only the status goes into the error.
                raise ProviderError(
                    f"groq status {response.status_code}",
                    transient=response.status_code not in INPUT_REJECTED_STATUSES,
                )
            return self._parse(response, model)
        raise ProviderError("groq retries exhausted")  # pragma: no cover

    @staticmethod
    def _failed_generation(response: httpx.Response) -> str | None:
        """Text of an answer Groq refused with 400 json_validate_failed, else None."""
        if response.status_code != httpx.codes.BAD_REQUEST:
            return None
        try:
            error = response.json().get("error") or {}
        except ValueError:
            return None
        if error.get("code") != "json_validate_failed":
            return None
        return str(error.get("failed_generation") or "")

    @staticmethod
    def _parse(response: httpx.Response, model: str) -> ProviderResponse:
        try:
            body = response.json()
            content = body["choices"][0]["message"]["content"] or ""
            usage = body.get("usage") or {}
            return ProviderResponse(
                content=content,
                prompt_tokens=int(usage.get("prompt_tokens", 0)),
                completion_tokens=int(usage.get("completion_tokens", 0)),
                model=str(body.get("model", model)),
            )
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError("groq returned a malformed response") from exc
