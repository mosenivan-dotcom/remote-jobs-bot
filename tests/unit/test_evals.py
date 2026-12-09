"""parse_resume eval dataset and scorer (no LLM calls)."""

import re

import pytest

from app.llm.schemas import Profile
from evals.parse_resume_eval import load_cases, prepare, score

TEXTS, EXPECTED = load_cases()


def test_dataset_is_complete() -> None:
    assert len(TEXTS) >= 10
    assert set(TEXTS) == set(EXPECTED)


@pytest.mark.parametrize("case", sorted(TEXTS))
def test_contacts_are_stripped_from_every_case(case: str) -> None:
    cleaned = prepare(TEXTS[case])
    assert not re.search(r"[\w.]+@[\w-]+\.\w+", cleaned), "email left"
    assert not re.search(r"\+7[\s(-]*\d{3}", cleaned), "phone left"
    assert "behance.net" not in cleaned and "github.com" not in cleaned


def test_names_are_stripped_from_headers() -> None:
    for case, name in [("01_accountant", "Смирнова"), ("07_recruiter", "Петрова")]:
        assert name not in prepare(TEXTS[case])


def perfect_accountant() -> Profile:
    return Profile(
        roles=["Главный бухгалтер"],
        skills=["1С:Бухгалтерия", "НДС", "1С:ЗУП", "Excel"],
        experience_years=11,
        level="senior",
        salary_min=120000,
        salary_currency="RUB",
        employment_form="labor_contract",
        employment_type="full",
    )


def test_score_accepts_matching_profile() -> None:
    assert score(perfect_accountant(), EXPECTED["01_accountant"]) == []


def test_score_reports_each_mismatch() -> None:
    profile = perfect_accountant().model_copy(
        update={"level": "junior", "experience_years": 2, "skills": ["Excel"], "salary_min": None}
    )
    failures = score(profile, EXPECTED["01_accountant"])
    assert len(failures) == 4


def test_score_catches_invented_values() -> None:
    profile = Profile(
        roles=["Копирайтер"],
        level="lead",
        experience_years=3,
        skills=["SEO", "редактура"],
        salary_min=1_000_000,
    )
    failures = score(profile, EXPECTED["08_copywriter"])
    assert any(f.startswith("level") for f in failures)
    assert any(f.startswith("salary_min") for f in failures)
