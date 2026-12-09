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
        if isinstance(value, str):
            aliases = {"РУБ": "RUB", "Р": "RUB", "₽": "RUB", "$": "USD", "€": "EUR"}
            upper = value.strip().upper().rstrip(".")
            return aliases.get(upper, upper)
        return value
