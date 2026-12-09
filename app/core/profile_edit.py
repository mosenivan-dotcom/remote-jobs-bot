"""Manual profile edits: which fields can be edited and how typed text is parsed."""

import re
from enum import StrEnum

from pydantic import ValidationError

from app.llm.schemas import Profile
from app.resume.contacts import PLACEHOLDER, strip_contacts


class EditableField(StrEnum):
    ROLES = "roles"
    SKILLS = "skills"
    EXPERIENCE_YEARS = "experience_years"
    LEVEL = "level"
    LANGUAGES = "languages"
    SALARY_MIN = "salary_min"
    SPHERES = "spheres"
    EMPLOYMENT_FORM = "employment_form"
    TIMEZONE = "timezone"
    EMPLOYMENT_TYPE = "employment_type"


LIST_FIELDS = {
    EditableField.ROLES,
    EditableField.SKILLS,
    EditableField.LANGUAGES,
    EditableField.SPHERES,
}
# Fields chosen with buttons; their options come from the schema enums.
CHOICE_FIELDS: dict[EditableField, tuple[str, ...]] = {
    EditableField.LEVEL: ("intern", "junior", "middle", "senior", "lead"),
    EditableField.EMPLOYMENT_FORM: ("labor_contract", "contractor", "any"),
    EditableField.EMPLOYMENT_TYPE: ("full", "part", "project", "any"),
}

_TIMEZONE = re.compile(r"^(?:utc|gmt|мск)?\s*([+-]\s*\d{1,2})?$", re.IGNORECASE)


class EditError(ValueError):
    """Typed value cannot be applied to the field."""


def split_list(text: str) -> list[str]:
    """Split user input by commas, semicolons or new lines; contacts are removed."""
    parts = (
        strip_contacts(part, strip_names=False).replace(PLACEHOLDER, " ")
        for part in re.split(r"[,;\n]", text)
    )
    return [cleaned for part in parts if (cleaned := " ".join(part.split()))]


def parse_number(text: str) -> float:
    cleaned = text.lower().replace(" ", "").replace(",", ".")
    multiplier = 1000 if cleaned.endswith(("k", "к", "тыс", "тыс.")) else 1
    match = re.search(r"\d+(?:\.\d+)?", cleaned)
    if match is None:
        raise EditError("not a number")
    return float(match.group(0)) * multiplier


def parse_timezone(text: str) -> str:
    value = text.strip().lower()
    if value in {"any", "любой", "не важно", "неважно"}:
        return "any"
    if value in {"мск", "москва"}:
        return "UTC+3"
    match = _TIMEZONE.match(value)
    if match is None or match.group(1) is None:
        raise EditError("not a timezone")
    offset = int(match.group(1).replace(" ", ""))
    if value.startswith("мск"):
        offset += 3
    if not -12 <= offset <= 14:
        raise EditError("offset out of range")
    return f"UTC{offset:+d}"


def apply_text(profile: Profile, field: EditableField, text: str) -> Profile:
    """Apply a typed value to a field; raises EditError if it cannot be understood."""
    value: object
    if field in LIST_FIELDS:
        value = split_list(text)
        if not value and field is EditableField.ROLES:
            raise EditError("roles cannot be empty")
    elif field is EditableField.EXPERIENCE_YEARS:
        value = parse_number(text)
    elif field is EditableField.SALARY_MIN:
        value = int(parse_number(text))
    elif field is EditableField.TIMEZONE:
        value = parse_timezone(text)
    else:
        raise EditError(f"{field} is chosen with buttons")
    return _validated(profile, field, value)


def apply_choice(profile: Profile, field: EditableField, value: str) -> Profile:
    """Apply a button choice to a field."""
    if value not in CHOICE_FIELDS.get(field, ()):
        raise EditError(f"unknown option {value!r} for {field}")
    return _validated(profile, field, value)


def _validated(profile: Profile, field: EditableField, value: object) -> Profile:
    data = profile.model_dump()
    data[field.value] = value
    if field is EditableField.SALARY_MIN and data.get("salary_currency") is None and value:
        data["salary_currency"] = "RUB"
    try:
        return Profile.model_validate(data)
    except ValidationError as exc:
        raise EditError(str(exc.error_count())) from exc
