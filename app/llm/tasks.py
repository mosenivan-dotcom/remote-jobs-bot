"""LLM tasks of the product, each bound to a prompt version and an output schema."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from app.llm.client import LLMClient
from app.llm.prompts import load_prompt
from app.llm.schemas import PostExtraction, Profile, RankedVacancy, RankResult
from app.resume.contacts import strip_contacts

PARSE_RESUME_VERSION = "v2"
EXTRACT_VACANCY_VERSION = "v2"
RANK_VERSION = "v1"
RANK_DESCRIPTION_CHARS = 500
RANK_FEEDBACK_TITLES = 5
_RANK_TAGS = ("profile", "liked", "disliked", "vacancies")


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


@dataclass(frozen=True)
class RankVacancy:
    """What rank sees of a vacancy (all of it is third-party, untrusted text)."""

    title: str
    company: str | None = None
    description: str = ""
    salary_from: int | None = None
    salary_to: int | None = None
    currency: str | None = None
    experience_level: str | None = None
    employment_type: str | None = None
    geo_restriction: str | None = None
    skills: list[str] = field(default_factory=list)


def _fence_rank(text: str) -> str:
    """Untrusted text in rank may not open or close any of the prompt's data blocks."""
    for tag in _RANK_TAGS:
        text = _fence(text, tag)
    return text


def _line(text: str) -> str:
    return " ".join(text.split())


def _profile_text(profile: Profile) -> str:
    salary = (
        f"{profile.salary_min} {profile.salary_currency or 'RUB'}" if profile.salary_min else None
    )
    parts = {
        "Desired roles": ", ".join(profile.roles),
        "Skills": ", ".join(profile.skills),
        "Experience, years": f"{profile.experience_years:g}"
        if profile.experience_years is not None
        else None,
        "Level": profile.level,
        "Languages": ", ".join(profile.languages),
        "Minimum monthly salary": salary,
        "Spheres": ", ".join(profile.spheres),
        "Employment type": profile.employment_type,
        "Paperwork": profile.employment_form,
        "Time zone": profile.timezone,
    }
    text = "\n".join(f"{key}: {value}" for key, value in parts.items() if value)
    # Fields can be typed by the user by hand: a phone or email there never reaches the LLM.
    return strip_contacts(text, strip_names=False)


def _salary_text(item: RankVacancy) -> str | None:
    if item.salary_from is None and item.salary_to is None:
        return None
    low = str(item.salary_from) if item.salary_from is not None else "?"
    high = str(item.salary_to) if item.salary_to is not None else "?"
    return f"{low}-{high} {item.currency or 'RUB'}"


def _vacancy_text(number: int, item: RankVacancy) -> str:
    head = f"[{number}] {_line(item.title)}"
    if item.company:
        head += f" — {_line(item.company)}"
    facts = {
        "Salary": _salary_text(item),
        "Level": item.experience_level,
        "Employment": item.employment_type,
        "Location limit": item.geo_restriction,
        "Skills": ", ".join(item.skills),
        "About": _line(item.description)[:RANK_DESCRIPTION_CHARS],
    }
    return "\n".join([head, *(f"{key}: {value}" for key, value in facts.items() if value)])


def _titles(titles: Sequence[str]) -> str:
    return "\n".join(_line(title) for title in titles[:RANK_FEEDBACK_TITLES]) or "-"


async def rank(
    client: LLMClient,
    profile: Profile,
    vacancies: Sequence[RankVacancy],
    *,
    liked: Sequence[str] = (),
    disliked: Sequence[str] = (),
    user_id: int | None = None,
) -> dict[int, RankedVacancy]:
    """Score vacancies against a profile; return answers by 0-based index in `vacancies`.

    Numbers the model invented or repeated are dropped, so a vacancy may be missing from
    the result: the caller treats it as not ranked.
    """
    if not vacancies:
        return {}
    prompt = load_prompt("rank", RANK_VERSION)
    listing = "\n\n".join(_vacancy_text(i, item) for i, item in enumerate(vacancies, 1))
    result = await client.complete(
        prompt,
        RankResult,
        {
            "profile": _fence_rank(_profile_text(profile)),
            "liked": _fence_rank(_titles(liked)),
            "disliked": _fence_rank(_titles(disliked)),
            "vacancies": _fence_rank(listing),
        },
        user_id=user_id,
    )
    answers: dict[int, RankedVacancy] = {}
    for item in result.items:
        index = item.id - 1
        if 0 <= index < len(vacancies) and index not in answers:
            answers[index] = item
    return answers
