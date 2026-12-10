"""extract_vacancy eval dataset and scorer (no LLM calls)."""

import re
from typing import Any

from app.core.vacancies import _HASHTAG, _REMOTE_MARKERS, clean_post_text
from app.llm.schemas import ExtractedVacancy, PostExtraction
from evals.extract_vacancy_eval import load_cases, metrics, passed, score

CASES = {case["id"]: case for case in load_cases()}


def test_dataset_size_and_traps() -> None:
    assert len(CASES) >= 30
    items = [v for case in CASES.values() for v in case["expected"]["vacancies"]]
    statuses = [v["remote"] for v in items]
    assert statuses.count("remote") >= 15
    assert statuses.count("hybrid") >= 5 and statuses.count("office") >= 5
    texts = " ".join(case["text"] for case in CASES.values()).casefold()
    for trap in ("гибрид", "первые 3 месяца", "выезды", "только для резидентов рф", "командировки"):
        assert trap in texts, trap
    assert sum(not case["expected"]["is_vacancy"] for case in CASES.values()) >= 5


def test_contacts_are_stripped_from_every_case() -> None:
    for case in CASES.values():
        cleaned = clean_post_text(case["text"], 4000)
        assert not re.search(r"[\w.]+@[\w-]+\.\w+", cleaned), case["id"]
        assert not re.search(r"(?<![\w@])@[A-Za-z]\w{3,}", cleaned), case["id"]
        assert "https://" not in cleaned, case["id"]


def remote_line(text: str) -> str:
    """First line of a post that says "remote" outside hashtags: a quote that passes the check."""
    for line in text.splitlines():
        if _REMOTE_MARKERS.search(_HASHTAG.sub(" ", line)):
            return line.strip()[:200]
    return text[:20]


def answer(case_id: str, **overrides: Any) -> PostExtraction:
    """A perfect answer for a case built from its expectations."""
    case = CASES[case_id]
    vacancies = []
    for want in case["expected"]["vacancies"]:
        remote = want["remote"]
        vacancies.append(
            ExtractedVacancy(
                title=want["title"].split("|")[0],
                company=want.get("company"),
                summary="Суть",
                salary_from=want.get("salary_from"),
                salary_to=want.get("salary_to"),
                remote_status=remote,
                remote_confidence=0.95,
                remote_quote=overrides.get("quote", remote_line(text_of(case_id))),
                geo_restriction="только РФ" if want.get("geo") else None,
            )
        )
    return PostExtraction(is_vacancy_post=case["expected"]["is_vacancy"], vacancies=vacancies)


def text_of(case_id: str) -> str:
    return clean_post_text(CASES[case_id]["text"], 4000)


def test_perfect_answers_pass() -> None:
    results = [score(CASES[cid], text_of(cid), answer(cid), 0.8) for cid in CASES]
    report = {"metrics": metrics(results)}
    failed = [r.case for r in results if not r.extraction_ok]
    # A perfect answer can still be hidden by the pre-filter; it must never be shown wrongly.
    assert not failed, failed
    assert report["metrics"]["false_remote"] == 0
    assert passed(report)


def test_office_answered_as_remote_is_a_false_remote() -> None:
    # The quote is real and says "remote", so the rules let it through: the scorer must count it.
    case_id = "04_first_months_office"
    wrong = answer(case_id, quote="Удалённая работа после испытательного срока")
    wrong.vacancies[0].remote_status = "remote"
    result = score(CASES[case_id], text_of(case_id), wrong, 0.8)
    assert result.remote == [(False, True)]
    m = metrics([result])
    assert m["false_remote"] == 1.0


def test_hybrid_quote_answered_as_remote_is_not_shown() -> None:
    case_id = "03_hybrid_explicit"
    quote = "гибрид, 2 дня в неделю в офисе в Москве (м. Белорусская), остальное — удалённо"
    wrong = answer(case_id, quote=quote)
    wrong.vacancies[0].remote_status = "remote"
    result = score(CASES[case_id], text_of(case_id), wrong, 0.8)
    assert result.remote == [(False, False)]


def test_missing_answer_and_wrong_count_fail_extraction() -> None:
    case_id = "09_digest_mixed"
    result = score(CASES[case_id], text_of(case_id), None, 0.8)
    assert not result.extraction_ok
    assert result.remote == [(True, False), (False, False), (False, False)]
    partial = answer(case_id)
    partial.vacancies = partial.vacancies[:1]
    assert not score(CASES[case_id], text_of(case_id), partial, 0.8).extraction_ok


def test_wrong_salary_fails_extraction() -> None:
    case_id = "01_smm_remote"
    wrong = answer(case_id)
    wrong.vacancies[0].salary_from = 1
    assert not score(CASES[case_id], text_of(case_id), wrong, 0.8).extraction_ok
