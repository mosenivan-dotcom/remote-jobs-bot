"""Source-independent vacancy rules: post cleaning, pre-filter, quote check, showability."""

import pytest

from app.core.vacancies import (
    clean_post_text,
    dedup_key,
    is_showable,
    post_url,
    prefilter,
    quote_in_text,
    verify_remote,
)

BODY = " Задачи: ведение соцсетей, контент-план, отчёты по охватам, работа с дизайнером."


def test_clean_post_text_removes_contacts_and_links() -> None:
    raw = (
        "SMM-менеджер\n\n\n\nПиши: @smm_hr_lead или hr@example.com\n"
        "Телефон +7 (999) 123-45-67\nАнкета https://forms.example/x"
    )
    cleaned = clean_post_text(raw, 1000)
    for leaked in ("@smm_hr_lead", "hr@example.com", "123-45-67", "forms.example"):
        assert leaked not in cleaned
    assert "SMM-менеджер" in cleaned
    assert "\n\n\n" not in cleaned


def test_clean_post_text_cuts_long_posts() -> None:
    cleaned = clean_post_text("слово " * 2000, 300)
    assert len(cleaned) <= 302
    assert cleaned.endswith("…")


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Удалённо, SMM", "too_short"),
        ("Формат: удалённо." + BODY, None),
        ("Remote, full-time." + BODY, None),
        ("Работа из дома, график 2/2." + BODY, None),
        ("#удаленка" + BODY, None),
        ("Формат: гибрид, 2 дня в офисе." + BODY, "office_or_hybrid"),
        ("Работа в офисе на Павелецкой." + BODY, "office_or_hybrid"),
        ("Кладовщик на склад, смены 2/2." + BODY, "no_remote_marker"),
    ],
)
def test_prefilter(text: str, reason: str | None) -> None:
    assert prefilter(text) == reason


def test_prefilter_ignores_contact_placeholders_in_length() -> None:
    assert prefilter("удалённо " + "[скрыто] " * 20) == "too_short"


def test_quote_check_tolerates_case_quotes_and_ellipsis() -> None:
    text = "Формат работы: «Полностью удалённо»,\nзанятость полная, ЗП от 100 000"
    assert quote_in_text("формат работы: полностью удалённо", text)
    assert quote_in_text("Формат работы ... занятость полная", text)
    assert quote_in_text("Полностью удаленно", text)  # ё/е
    assert not quote_in_text("работа из дома", text)
    assert not quote_in_text(None, text)
    assert not quote_in_text("...", text)


def test_unverified_remote_becomes_unclear() -> None:
    text = "Менеджер, офис в Москве"
    assert verify_remote("remote", 0.95, "полностью удалённо", text).status == "unclear"
    assert verify_remote("remote", 0.95, None, text).confidence <= 0.5
    assert verify_remote("hybrid", 0.9, None, text).status == "hybrid"


def test_remote_quote_must_say_remote() -> None:
    text = "#удаленка\nМенеджер. Офис в Москве. Работа полностью удалённо, из любого города."
    verified = verify_remote("remote", 0.95, "Работа полностью удалённо", text)
    assert (verified.status, verified.confidence) == ("remote", 0.95)
    # A quote without a remote signal (e.g. from a neighbouring digest item) cannot show it.
    assert verify_remote("remote", 0.95, "Офис в Москве", text).confidence < 0.8
    # Remote only in a hashtag is merely implied.
    assert verify_remote("remote", 0.95, "#удаленка", text).confidence < 0.8


@pytest.mark.parametrize(
    ("status", "confidence", "active", "shown"),
    [
        ("remote", 0.8, True, True),
        ("remote", 0.79, True, False),
        ("remote", 0.99, False, False),
        ("hybrid", 1.0, True, False),
        ("office", 1.0, True, False),
        ("unclear", 1.0, True, False),
    ],
)
def test_only_confident_active_remote_is_shown(
    status: str, confidence: float, active: bool, shown: bool
) -> None:
    assert is_showable(status, confidence, active, threshold=0.8) is shown


def test_dedup_key_normalizes_title_and_company() -> None:
    a = dedup_key("Python-разработчик ", "ООО «Ёлка»", 100, 200)
    b = dedup_key("python разработчик", "ооо елка", 100, 200)
    assert a == b and len(a) == 64
    assert a != dedup_key("python разработчик", "ооо елка", 100, None)


def test_post_url() -> None:
    assert post_url("@zdemcv", 42) == "https://t.me/zdemcv/42"


@pytest.mark.parametrize(
    ("quote", "shown"),
    [
        ("Удалённо + командировки к клиентам по России до 40% времени.", False),
        ("Удалённо, но выезды на объекты раз в месяц", False),
        ("Удалённо, 2 дня в неделю в офисе", False),
        ("Полностью удалённо, офис не нужен", True),
        ("Работа удалённо из любой точки мира", True),
    ],
)
def test_remote_quote_with_onsite_duties_is_doubtful(quote: str, shown: bool) -> None:
    verdict = verify_remote("remote", 0.95, quote, f"Вакансия. {quote}")
    assert is_showable(verdict.status, verdict.confidence, True, 0.8) is shown
