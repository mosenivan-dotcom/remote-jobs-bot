"""Pydantic schemas for LLM inputs and outputs. Every LLM answer is validated against one."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Level = Literal["intern", "junior", "middle", "senior", "lead"]
# Employment paperwork: labour contract (ТК) / contractor (ИП or самозанятость) / any.
EmploymentForm = Literal["labor_contract", "contractor", "any"]
EmploymentType = Literal["full", "part", "project", "any"]
Currency = Literal["RUB", "USD", "EUR", "KZT", "BYN", "UAH"]

ShortStr = Annotated[str, Field(min_length=1, max_length=80)]


def _clean_list(values: Any, limit: int) -> list[str]:
    """Trim, drop empties and case-insensitive duplicates, cap the length."""
    if values is None:
        return []
    if not isinstance(values, list):
        raise TypeError("expected a list")
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = " ".join(str(value).split())[:80]
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            result.append(text)
    return result[:limit]


def _normalize_currency(value: Any) -> Any:
    if isinstance(value, str):
        aliases = {"РУБ": "RUB", "Р": "RUB", "₽": "RUB", "$": "USD", "€": "EUR"}
        upper = value.strip().upper().rstrip(".")
        return aliases.get(upper, upper)
    return value


class Profile(BaseModel):
    """Job search profile built from a resume, a form and the user's answers."""

    model_config = ConfigDict(extra="forbid")

    roles: list[ShortStr] = Field(
        default_factory=list, description="Desired job titles, most relevant first (1-5)."
    )
    skills: list[ShortStr] = Field(
        default_factory=list, description="Professional skills and tools (up to 30)."
    )
    experience_years: float | None = Field(
        default=None, ge=0, le=60, description="Total relevant work experience in years."
    )
    level: Level | None = Field(default=None, description="Seniority level.")
    languages: list[ShortStr] = Field(
        default_factory=list,
        description="Languages with level, e.g. 'русский — родной', 'английский — B2'.",
    )
    salary_min: int | None = Field(
        default=None, ge=0, description="Minimum expected monthly salary, a number."
    )
    salary_currency: Currency | None = Field(default=None, description="Currency of salary_min.")
    spheres: list[ShortStr] = Field(
        default_factory=list, description="Industries / professional areas (up to 5)."
    )
    employment_form: EmploymentForm | None = Field(
        default=None, description="Preferred paperwork, only if stated."
    )
    timezone: str | None = Field(
        default=None,
        max_length=16,
        description="Preferred working time zone like 'UTC+3', or 'any'. Only if stated.",
    )
    employment_type: EmploymentType | None = Field(
        default=None, description="Full-time, part-time or project work, only if stated."
    )

    @field_validator("roles", "spheres", mode="before")
    @classmethod
    def _short_lists(cls, value: Any) -> list[str]:
        return _clean_list(value, 5)

    @field_validator("skills", mode="before")
    @classmethod
    def _skills(cls, value: Any) -> list[str]:
        return _clean_list(value, 30)

    @field_validator("languages", mode="before")
    @classmethod
    def _languages(cls, value: Any) -> list[str]:
        return _clean_list(value, 10)

    @field_validator("salary_currency", mode="before")
    @classmethod
    def _currency(cls, value: Any) -> Any:
        return _normalize_currency(value)


RemoteStatus = Literal["remote", "hybrid", "office", "unclear"]
VacancyEmployment = Literal["full", "part", "project"]
MAX_VACANCIES_PER_POST = 5


def _optional_text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())[:limit]
    return text or None


class ExtractedVacancy(BaseModel):
    """One vacancy found in a channel post, with the remote-work verdict."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=300, description="Job title as in the post.")
    company: str | None = Field(default=None, description="Employer name, null if not stated.")
    summary: str = Field(
        min_length=1,
        max_length=600,
        description="1-3 sentences in Russian: what the job is and key conditions.",
    )
    salary_from: int | None = Field(default=None, ge=0, description="Monthly salary from.")
    salary_to: int | None = Field(default=None, ge=0, description="Monthly salary to.")
    currency: Currency | None = Field(default=None, description="Currency of the salary.")
    salary_gross: bool | None = Field(
        default=None, description="true if before tax, false if net, null if not stated."
    )
    employment_type: VacancyEmployment | None = Field(
        default=None, description="full, part or project; null if not stated."
    )
    experience_level: Level | None = Field(default=None, description="Seniority if stated.")
    skills: list[ShortStr] = Field(default_factory=list, description="Up to 20 skills/tools.")
    remote_status: RemoteStatus = Field(description="Work format verdict.")
    remote_confidence: float = Field(ge=0, le=1, description="Confidence of remote_status.")
    remote_quote: str | None = Field(
        default=None, description="Exact fragment of the post that supports remote_status."
    )
    geo_restriction: str | None = Field(
        default=None, description="Where the worker must live or time zone, e.g. 'только РФ'."
    )

    @field_validator("company", mode="before")
    @classmethod
    def _company(cls, value: Any) -> str | None:
        return _optional_text(value, 300)

    @field_validator("remote_quote", mode="before")
    @classmethod
    def _quote(cls, value: Any) -> str | None:
        return _optional_text(value, 300)

    @field_validator("geo_restriction", mode="before")
    @classmethod
    def _geo(cls, value: Any) -> str | None:
        return _optional_text(value, 200)

    @field_validator("title", "summary", mode="before")
    @classmethod
    def _squash(cls, value: Any) -> Any:
        return " ".join(value.split()) if isinstance(value, str) else value

    @field_validator("skills", mode="before")
    @classmethod
    def _skills(cls, value: Any) -> list[str]:
        return _clean_list(value, 20)

    @field_validator("currency", mode="before")
    @classmethod
    def _currency(cls, value: Any) -> Any:
        return _normalize_currency(value)


class PostExtraction(BaseModel):
    """Result of extract_vacancy for one post: up to 5 vacancies or none."""

    model_config = ConfigDict(extra="forbid")

    is_vacancy_post: bool = Field(
        description="true if the post offers at least one job; false for ads, resumes, news."
    )
    vacancies: list[ExtractedVacancy] = Field(
        default_factory=list, description="Vacancies in the post, at most 5."
    )

    @field_validator("vacancies", mode="after")
    @classmethod
    def _cap(cls, value: list[ExtractedVacancy]) -> list[ExtractedVacancy]:
        return value[:MAX_VACANCIES_PER_POST]


MAX_REASON_CHARS = 300


class RankedVacancy(BaseModel):
    """Score of one vacancy from the list given to rank."""

    model_config = ConfigDict(extra="forbid")

    id: int = Field(ge=1, description="Number of the vacancy in the list.")
    score: int = Field(ge=0, le=100, description="How well the vacancy fits the profile, 0-100.")
    reason: str = Field(
        min_length=1,
        max_length=MAX_REASON_CHARS,
        description="1-2 short lines in Russian addressed to the job seeker: why it fits or not.",
    )

    @field_validator("reason", mode="before")
    @classmethod
    def _reason(cls, value: Any) -> Any:
        if isinstance(value, str):
            return " ".join(value.split())[:MAX_REASON_CHARS]
        return value


class RankResult(BaseModel):
    """Answer of rank: one item per vacancy of the list."""

    model_config = ConfigDict(extra="forbid")

    items: list[RankedVacancy] = Field(description="One item per vacancy, in any order.")
