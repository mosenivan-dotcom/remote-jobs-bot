"""Clarifying questions: what is missing in the profile, asked as buttons (max 3).

The set of questions is fixed by the spec, so it is computed in code rather than by an
LLM (see docs/decisions.md). The bot maps question keys and option values to texts.
"""

from dataclasses import dataclass
from enum import StrEnum

from app.llm.schemas import Profile

MAX_QUESTIONS = 3
ANY = "any"
SALARY_OPTIONS_RUB = ("50000", "100000", "150000", "200000", "300000", ANY)


class QuestionKey(StrEnum):
    SALARY_MIN = "salary_min"
    EMPLOYMENT_FORM = "employment_form"
    TIMEZONE = "timezone"
    EMPLOYMENT_TYPE = "employment_type"


@dataclass(frozen=True)
class Question:
    key: QuestionKey
    options: tuple[str, ...]


QUESTIONS: dict[QuestionKey, Question] = {
    QuestionKey.SALARY_MIN: Question(QuestionKey.SALARY_MIN, SALARY_OPTIONS_RUB),
    QuestionKey.EMPLOYMENT_FORM: Question(
        QuestionKey.EMPLOYMENT_FORM, ("labor_contract", "contractor", ANY)
    ),
    QuestionKey.TIMEZONE: Question(QuestionKey.TIMEZONE, ("UTC+2", "UTC+3", "UTC+5", "UTC+7", ANY)),
    QuestionKey.EMPLOYMENT_TYPE: Question(
        QuestionKey.EMPLOYMENT_TYPE, ("full", "part", "project", ANY)
    ),
}


def pending_questions(profile: Profile) -> list[QuestionKey]:
    """Keys of questions whose answers are missing in the profile, in priority order.

    A salary of 0 means "any" and counts as answered.
    """
    missing = [key for key in QuestionKey if getattr(profile, key.value) is None]
    return missing[:MAX_QUESTIONS]


def apply_answer(profile: Profile, key: QuestionKey, value: str) -> Profile:
    """Return a copy of the profile with the answer applied; unknown values raise ValueError."""
    if value not in QUESTIONS[key].options:
        raise ValueError(f"unknown option {value!r} for {key}")
    if key is QuestionKey.SALARY_MIN:
        if value == ANY:
            return profile.model_copy(update={"salary_min": 0, "salary_currency": None})
        return profile.model_copy(update={"salary_min": int(value), "salary_currency": "RUB"})
    return Profile.model_validate({**profile.model_dump(), key.value: value})
