"""LLM tasks of the product, each bound to a prompt version and an output schema."""

from datetime import date

from app.llm.client import LLMClient
from app.llm.prompts import load_prompt
from app.llm.schemas import Profile

PARSE_RESUME_VERSION = "v2"


def _fence(text: str, tag: str) -> str:
    """Keep untrusted text from closing its own data block."""
    return text.replace(f"</{tag}>", f"</ {tag}>")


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
