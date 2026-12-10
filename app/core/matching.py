"""Pure matching rules: search terms from a profile, skill overlap, duplicates, source label."""

import re
from collections.abc import Iterable, Sequence
from typing import Protocol

from app.llm.schemas import Profile

MAX_TERMS = 35
MAX_MATCHED_SKILLS = 3
MIN_TERM_CHARS = 2
_TELEGRAM_URL = re.compile(r"^https://t\.me/([A-Za-z0-9_]+)/\d+")


def _fold(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


def search_terms(profile: Profile) -> list[str]:
    """Full-text search terms: desired roles first, then skills, without duplicates."""
    seen: set[str] = set()
    terms: list[str] = []
    for value in [*profile.roles, *profile.skills]:
        folded = _fold(value)
        # "C#" or "C++" would search for the letter "c" and match noise.
        if len(re.sub(r"\W", "", folded)) < MIN_TERM_CHARS:
            continue
        if folded not in seen:
            seen.add(folded)
            terms.append(" ".join(value.split()))
    return terms[:MAX_TERMS]


def matched_skills(profile: Profile, title: str, skills: Iterable[str]) -> list[str]:
    """Profile skills the vacancy names (in its skills or title), for a card without rank."""
    vacancy = {_fold(skill) for skill in skills}
    folded_title = _fold(title)
    found = [
        skill
        for skill in profile.skills
        if _fold(skill) in vacancy
        or re.search(rf"(?<!\w){re.escape(_fold(skill))}(?!\w)", folded_title)
    ]
    return found[:MAX_MATCHED_SKILLS]


class _Keyed(Protocol):
    @property
    def dedup_key(self) -> str: ...


def unique_by_dedup_key[K: _Keyed](items: Sequence[K]) -> list[K]:
    """Keep the first item of each dedup_key: one card per vacancy within a digest."""
    seen: set[str] = set()
    result: list[K] = []
    for item in items:
        if item.dedup_key not in seen:
            seen.add(item.dedup_key)
            result.append(item)
    return result


def source_label(source: str, url: str) -> str:
    """Where the vacancy comes from, as shown on the card: "@channel" for Telegram."""
    if source == "telegram":
        match = _TELEGRAM_URL.match(url)
        if match:
            return f"@{match.group(1)}"
    return source
