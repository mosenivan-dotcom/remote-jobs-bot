"""Single entry point for every LLM call in the project.

The client renders a versioned prompt, calls the configured provider, validates the
answer against a pydantic schema (one retry on an invalid answer) and reports token
usage and cost to a metrics sink. Prompt and answer texts are never logged.
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal

from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.llm.prompts import Prompt
from app.llm.providers.base import LLMProvider, ProviderError
from app.llm.providers.fake import FakeProvider
from app.llm.providers.groq import GroqProvider

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """The task could not be completed: provider failure or invalid answer after a retry."""


class LLMUnavailableError(LLMError):
    """The provider failed (network, rate limit, outage): the input itself is not at fault."""


@dataclass(frozen=True)
class LLMCallRecord:
    user_id: int | None
    task: str
    provider: str
    model: str
    prompt_version: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal
    latency_ms: int
    ok: bool


MetricsSink = Callable[[LLMCallRecord], Awaitable[None]]


def _extract_json(content: str) -> str:
    """Tolerate a JSON object wrapped in prose or a markdown fence."""
    start, end = content.find("{"), content.rfind("}")
    return content[start : end + 1] if start != -1 and end > start else content


class LLMClient:
    def __init__(
        self,
        provider: LLMProvider,
        model: str,
        price_input_per_m: float = 0.0,
        price_output_per_m: float = 0.0,
        metrics: MetricsSink | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self._price_in = Decimal(str(price_input_per_m))
        self._price_out = Decimal(str(price_output_per_m))
        self._metrics = metrics

    async def complete[T: BaseModel](
        self,
        prompt: Prompt,
        schema: type[T],
        variables: dict[str, str],
        user_id: int | None = None,
    ) -> T:
        """Run a prompt and return the answer parsed into `schema`."""
        json_schema = schema.model_json_schema()
        system, user = prompt.render(
            schema=json.dumps(json_schema, ensure_ascii=False), **variables
        )
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]

        for attempt in (1, 2):
            started = time.monotonic()
            try:
                response = await self.provider.chat(
                    messages, model=self.model, schema_name=prompt.task, json_schema=json_schema
                )
            except asyncio.CancelledError:
                # A call cut by a deadline may still have cost tokens: keep it in the metrics.
                await self._record(prompt, user_id, 0, 0, started, ok=False)
                raise
            except ProviderError as exc:
                await self._record(prompt, user_id, 0, 0, started, ok=False)
                logger.error("llm task=%s provider error: %s", prompt.task, exc)
                if exc.transient:
                    raise LLMUnavailableError(str(exc)) from exc
                raise LLMError(str(exc)) from exc
            try:
                result = schema.model_validate_json(_extract_json(response.content))
            except ValidationError as exc:
                await self._record(
                    prompt,
                    user_id,
                    response.prompt_tokens,
                    response.completion_tokens,
                    started,
                    ok=False,
                )
                errors = exc.errors(include_input=False, include_url=False)
                logger.warning(
                    "llm task=%s invalid answer (attempt %d): %d errors",
                    prompt.task,
                    attempt,
                    len(errors),
                )
                messages = [
                    *messages,
                    {"role": "assistant", "content": response.content},
                    {
                        "role": "user",
                        "content": "The answer failed validation: "
                        + json.dumps(errors, ensure_ascii=False, default=str)[:2000]
                        + ". Reply again with only a JSON object matching the schema.",
                    },
                ]
                continue
            await self._record(
                prompt, user_id, response.prompt_tokens, response.completion_tokens, started, True
            )
            return result

        logger.error("llm task=%s invalid answer after retry", prompt.task)
        raise LLMError(f"{prompt.task}: invalid answer after retry")

    async def _record(
        self,
        prompt: Prompt,
        user_id: int | None,
        prompt_tokens: int,
        completion_tokens: int,
        started: float,
        ok: bool,
    ) -> None:
        cost = (
            Decimal(prompt_tokens) * self._price_in + Decimal(completion_tokens) * self._price_out
        ) / Decimal(1_000_000)
        record = LLMCallRecord(
            user_id=user_id,
            task=prompt.task,
            provider=self.provider.name,
            model=self.model,
            prompt_version=prompt.version,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost,
            latency_ms=int((time.monotonic() - started) * 1000),
            ok=ok,
        )
        logger.info(
            "llm task=%s model=%s ok=%s tokens=%d/%d cost=%s ms=%d",
            record.task,
            record.model,
            record.ok,
            record.prompt_tokens,
            record.completion_tokens,
            record.cost_usd,
            record.latency_ms,
        )
        if self._metrics is not None:
            try:
                await self._metrics(record)
            except Exception:
                logger.exception("failed to store llm metrics")


def build_llm_client(
    settings: Settings,
    metrics: MetricsSink | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> LLMClient:
    """Create the client for the provider chosen in the config.

    `model` overrides LLM_MODEL for a task with its own model (e.g. LLM_EXTRACT_MODEL),
    which on Groq also means its own rate-limit quota. `reasoning_effort` overrides
    LLM_REASONING_EFFORT for that model (values differ between model families).
    """
    provider: LLMProvider
    if settings.llm_provider == "groq":
        if settings.groq_api_key is None:
            raise RuntimeError("GROQ_API_KEY is not set")
        provider = GroqProvider(
            api_key=settings.groq_api_key.get_secret_value(),
            base_url=settings.groq_base_url,
            timeout=settings.llm_timeout_seconds,
            reasoning_effort=reasoning_effort or settings.llm_reasoning_effort or None,
        )
    else:
        provider = FakeProvider()
    return LLMClient(
        provider,
        model=model or settings.llm_model,
        price_input_per_m=settings.llm_price_input_per_m,
        price_output_per_m=settings.llm_price_output_per_m,
        metrics=metrics,
    )
