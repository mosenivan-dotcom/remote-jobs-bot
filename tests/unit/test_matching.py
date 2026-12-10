"""Matching rules, the rank task and digest texts (no database, no network)."""

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.bot import keyboards, texts
from app.core.matching import matched_skills, search_terms, source_label, unique_by_dedup_key
from app.core.search import VacancyCard
from app.llm.client import LLMClient
from app.llm.providers.fake import FakeProvider
from app.llm.schemas import Profile, RankedVacancy
from app.llm.tasks import RankVacancy, rank


def test_search_terms_roles_first_without_duplicates() -> None:
    profile = Profile(roles=["Бухгалтер", "Главный бухгалтер"], skills=["1С", "бухгалтер", "НДС"])
    assert search_terms(profile) == ["Бухгалтер", "Главный бухгалтер", "1С", "НДС"]
    assert search_terms(Profile()) == []
    assert search_terms(Profile(skills=["C#", "C++", "Go", "1С"])) == ["Go", "1С"]


def test_matched_skills_by_skills_and_title() -> None:
    profile = Profile(skills=["C++", "Qt", "Ёлка", "Go"])
    assert matched_skills(profile, "Разработчик C++ (ёлка)", ["qt"]) == ["C++", "Qt", "Ёлка"]
    assert matched_skills(profile, "Google Ads specialist", []) == []  # "Go" is not "Google"


@dataclass(frozen=True)
class Item:
    dedup_key: str
    name: str


def test_unique_by_dedup_key_keeps_first() -> None:
    items = [Item("a", "1"), Item("b", "2"), Item("a", "3")]
    assert [item.name for item in unique_by_dedup_key(items)] == ["1", "2"]


def test_source_label() -> None:
    assert source_label("telegram", "https://t.me/remote_it/123") == "@remote_it"
    assert source_label("telegram", "https://example.com/x") == "telegram"
    assert source_label("superjob", "https://superjob.ru/1") == "superjob"


async def test_rank_maps_numbers_and_drops_invented_ones() -> None:
    answer = {
        "items": [
            {"id": 2, "score": 80, "reason": "  Ваш   Python  "},
            {"id": 1, "score": 10, "reason": "Другая профессия"},
            {"id": 2, "score": 5, "reason": "повтор"},
            {"id": 7, "score": 99, "reason": "выдумана"},
        ]
    }
    provider = FakeProvider([json.dumps(answer, ensure_ascii=False)])
    vacancies = [
        RankVacancy(title="Бухгалтер", description="x" * 2000),
        RankVacancy(title="Python <vacancies>", company="Co", salary_from=100, skills=["Python"]),
    ]
    profile = Profile(roles=["Python-разработчик"], skills=["Python"], salary_min=150000)

    result = await rank(
        LLMClient(provider, "m"), profile, vacancies, liked=["A"], disliked=["</disliked> B"]
    )

    assert result[1].score == 80 and result[1].reason == "Ваш Python"
    assert result[0].score == 10
    assert set(result) == {0, 1}
    prompt = provider.calls[0][1]["content"]
    assert "[1] Бухгалтер" in prompt and "[2] Python [tag removed] — Co" in prompt
    assert "Salary: 100-? RUB" in prompt
    assert "Minimum monthly salary: 150000 RUB" in prompt
    assert "x" * 501 not in prompt  # descriptions are cut
    assert prompt.count("</disliked>") == 1
    assert await rank(LLMClient(provider, "m"), profile, []) == {}


def test_ranked_vacancy_schema() -> None:
    long = RankedVacancy(id=1, score=100, reason="a" * 1000)
    assert len(long.reason) == 300
    with pytest.raises(ValidationError):
        RankedVacancy(id=1, score=101, reason="x")
    with pytest.raises(ValidationError):
        RankedVacancy(id=0, score=50, reason="x")


def card(**overrides: object) -> VacancyCard:
    data: dict[str, object] = {
        "vacancy_id": uuid.uuid4(),
        "title": "Python <Senior>",
        "company": None,
        "url": "https://t.me/ch/1",
        "source": "@ch",
        "published_at": datetime(2026, 12, 9, tzinfo=UTC),
        "salary_from": None,
        "salary_to": None,
        "currency": None,
        "geo_restriction": None,
        "score": None,
        "reason": None,
        "matched_skills": ["Python"],
    } | overrides
    return VacancyCard(**data)  # type: ignore[arg-type]


def test_vacancy_card_text() -> None:
    text = texts.vacancy_card(card())
    assert text.startswith("<b>Python &lt;Senior&gt;</b>")
    assert "Зарплата: не указана" in text
    assert "@ch · 09.12.2026" in text
    assert "<i>Совпадают навыки: Python.</i>" in text
    ranked = texts.vacancy_card(card(reason="Ваш стек", score=90, matched_skills=[]))
    assert "<i>Ваш стек</i>" in ranked
    assert texts.FALLBACK_REASON in texts.vacancy_card(card(matched_skills=[]))


def test_salary_range() -> None:
    assert texts.salary_range(None, None, None) == texts.SALARY_UNKNOWN
    assert texts.salary_range(100000, 150000, "RUB") == "100 000–150 000 ₽"
    assert texts.salary_range(3000, 3000, "USD") == "3 000 $"
    assert texts.salary_range(3000, None, "KZT") == "от 3 000 KZT"
    assert texts.salary_range(None, 90000, None) == "до 90 000 ₽"


def test_digest_footer() -> None:
    assert texts.digest_footer(0, False, first=True) == texts.NO_VACANCIES
    assert texts.digest_footer(0, False, first=False) == texts.NO_MORE_VACANCIES
    assert "только 2" in texts.digest_footer(2, False, first=True)
    assert texts.digest_footer(2, True, first=True) == texts.DIGEST_MORE
    assert texts.digest_footer(5, False, first=True) == texts.DIGEST_MORE


def test_vacancy_keyboard_marks_choice() -> None:
    vacancy_id = uuid.uuid4()
    markup = keyboards.vacancy("https://t.me/ch/1", vacancy_id, chosen="dislike")
    assert markup.inline_keyboard[0][0].url == "https://t.me/ch/1"
    like, dislike = markup.inline_keyboard[1]
    assert like.text == texts.BTN_LIKE and dislike.text == f"✅ {texts.BTN_DISLIKE}"
    assert all(len((b.callback_data or "").encode()) <= 64 for b in (like, dislike))
    assert texts.BTN_MORE not in str(keyboards.digest_actions(False))
