"""Pure core logic: clarifying questions, manual edits, rate limiter."""

import pytest

from app.core.clarify import QuestionKey, apply_answer, pending_questions
from app.core.limits import RateLimiter
from app.core.profile_edit import (
    EditableField,
    EditError,
    apply_choice,
    apply_text,
    parse_timezone,
)
from app.core.service import clean_user_input, level_for_years
from app.llm.schemas import Profile


def test_at_most_three_questions_in_priority_order() -> None:
    assert pending_questions(Profile()) == [
        QuestionKey.SALARY_MIN,
        QuestionKey.EMPLOYMENT_FORM,
        QuestionKey.TIMEZONE,
    ]


def test_only_missing_fields_are_asked() -> None:
    profile = Profile(salary_min=100000, timezone="UTC+3")
    assert pending_questions(profile) == [QuestionKey.EMPLOYMENT_FORM, QuestionKey.EMPLOYMENT_TYPE]


def test_complete_profile_has_no_questions() -> None:
    profile = Profile(salary_min=0, employment_form="any", timezone="any", employment_type="full")
    assert pending_questions(profile) == []


def test_salary_answer() -> None:
    profile = apply_answer(Profile(), QuestionKey.SALARY_MIN, "150000")
    assert (profile.salary_min, profile.salary_currency) == (150000, "RUB")
    anything = apply_answer(profile, QuestionKey.SALARY_MIN, "any")
    assert anything.salary_min == 0
    assert QuestionKey.SALARY_MIN not in pending_questions(anything)


def test_enum_answers_and_unknown_option() -> None:
    assert apply_answer(Profile(), QuestionKey.EMPLOYMENT_FORM, "contractor").employment_form == (
        "contractor"
    )
    assert apply_answer(Profile(), QuestionKey.TIMEZONE, "UTC+5").timezone == "UTC+5"
    with pytest.raises(ValueError):
        apply_answer(Profile(), QuestionKey.EMPLOYMENT_TYPE, "freelance")


def test_text_edits() -> None:
    profile = Profile(roles=["Бухгалтер"])
    assert apply_text(profile, EditableField.SKILLS, "1С; Excel, НДС\nУСН").skills == [
        "1С",
        "Excel",
        "НДС",
        "УСН",
    ]
    assert apply_text(profile, EditableField.EXPERIENCE_YEARS, "3,5 года").experience_years == 3.5
    salary = apply_text(profile, EditableField.SALARY_MIN, "120 тыс")
    assert (salary.salary_min, salary.salary_currency) == (120000, "RUB")
    assert apply_text(profile, EditableField.SALARY_MIN, "90 000").salary_min == 90000


@pytest.mark.parametrize(
    ("field", "text"),
    [
        (EditableField.ROLES, " , "),
        (EditableField.EXPERIENCE_YEARS, "много"),
        (EditableField.EXPERIENCE_YEARS, "100"),
        (EditableField.TIMEZONE, "где-то"),
        (EditableField.LEVEL, "senior"),
    ],
)
def test_bad_text_edits(field: EditableField, text: str) -> None:
    with pytest.raises(EditError):
        apply_text(Profile(roles=["x"]), field, text)


def test_choice_edits() -> None:
    assert apply_choice(Profile(), EditableField.LEVEL, "lead").level == "lead"
    with pytest.raises(EditError):
        apply_choice(Profile(), EditableField.LEVEL, "guru")
    with pytest.raises(EditError):
        apply_choice(Profile(), EditableField.SKILLS, "x")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("UTC+3", "UTC+3"),
        ("gmt -5", "UTC-5"),
        ("+7", "UTC+7"),
        ("мск", "UTC+3"),
        ("МСК+2", "UTC+5"),
        ("любой", "any"),
    ],
)
def test_parse_timezone(text: str, expected: str) -> None:
    assert parse_timezone(text) == expected


def test_parse_timezone_out_of_range() -> None:
    with pytest.raises(EditError):
        parse_timezone("UTC+20")


@pytest.mark.parametrize(
    ("years", "level"), [(0, "intern"), (2, "junior"), (4, "middle"), (10, "senior")]
)
def test_level_for_years(years: float, level: str) -> None:
    assert level_for_years(years) == level


class FakeCounters:
    def __init__(self) -> None:
        self.values: dict[str, int] = {}
        self.ttl: dict[str, int] = {}

    async def incr(self, name: str) -> int:
        self.values[name] = self.values.get(name, 0) + 1
        return self.values[name]

    async def expire(self, name: str, time: int) -> bool:
        self.ttl[name] = time
        return True


async def test_rate_limiter() -> None:
    store = FakeCounters()
    limiter = RateLimiter(store, limit=2, window_seconds=60)
    assert await limiter.allow("1")
    assert await limiter.allow("1")
    assert not await limiter.allow("1")
    assert await limiter.allow("2")
    assert store.ttl == {"rate:1": 60, "rate:2": 60}


def test_contacts_are_removed_from_typed_lists() -> None:
    profile = apply_text(
        Profile(roles=["x"]),
        EditableField.SKILLS,
        "Adobe Photoshop, ivan@mail.ru, +7 999 123 45 67",
    )
    assert profile.skills == ["Adobe Photoshop"]


def test_clean_user_input() -> None:
    assert clean_user_input("Дизайнер, пишите @ivan_design") == "Дизайнер, пишите"
