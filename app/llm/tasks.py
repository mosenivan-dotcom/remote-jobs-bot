"""LLM tasks of the product, each bound to a prompt version and an output schema."""

import re
from datetime import date

from app.llm.client import LLMClient
from app.llm.prompts import load_prompt
from app.llm.schemas import PostExtraction, Profile

PARSE_RESUME_VERSION = "v2"
EXTRACT_VACANCY_VERSION = "v1"


def _fence(text: str, tag: str) -> str:
    """Keep untrusted text from opening or closing its own data block (any case/spacing)."""
    return re.sub(rf"<\s*/?\s*{tag}\s*>", "[tag removed]", text, flags=re.IGNORECASE)


async def parse_resume(
    client: LLMClient, resume_text: str, user_id: int | None = None, today: date | None = None
) -> Profile:
    """Build a profile from resume text. The text must already have contacts removed."""
    prompt = load_prompt("parse_resume", PARSE_RESUME_VERSION)
    return await client.complete(
        prompt,
        Profile,
        {
            "resume": _fence(resume_text, "resume"),
            "today": (today or date.today()).isoformat(),
        },
        user_id=user_id,
    )


async def extract_vacancy(client: LLMClient, post_text: str, channel: str) -> PostExtraction:
    """Find vacancies in a channel post and judge their work format (one LLM call).

    The text must already have contacts removed.
    """
    prompt = load_prompt("extract_vacancy", EXTRACT_VACANCY_VERSION)
    return await client.complete(
        prompt,
        PostExtraction,
        {"post": _fence(post_text, "post"), "channel": channel.lstrip("@")},
    )
