"""Removal of contacts and identifying details from resume text.

Runs before the text is stored or sent to an LLM. Heuristic by nature: it errs on
the side of removing too much (a lost phone-like number is cheaper than a leaked one).
"""

import re

PLACEHOLDER = "[скрыто]"

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.UNICODE)
_URL = re.compile(
    r"(?:https?://|www\.)\S+"
    r"|\b(?:t\.me|telegram\.me|vk\.com|vk\.ru|linkedin\.com|github\.com|gitlab\.com|"
    r"facebook\.com|fb\.com|instagram\.com|ok\.ru|habr\.com|career\.habr\.com|hh\.ru|"
    r"wa\.me|twitter\.com|x\.com|behance\.net|dribbble\.com)/\S*",
    re.IGNORECASE,
)
_HANDLE = re.compile(r"(?<![\w@])@[A-Za-z][A-Za-z0-9_]{3,31}\b")
# Phone candidates: optional country code, then groups of digits split by spaces,
# dashes or parentheses. The digit count is checked separately.
_PHONE = re.compile(r"(?<![\w+])\+?\(?\d[\d\s\-()]{8,20}\d(?!\w)")
_LABELLED_LINE = re.compile(
    r"^(?P<label>\s*(?:тел(?:ефон)?|моб(?:ильный)?|phone|mobile|e-?mail|почта|эл\.? ?почта|"
    r"telegram|телеграм|tg|skype|скайп|whats ?app|ватсап|viber|вайбер|vk|вконтакте|linkedin|"
    r"github|контакты|contacts?|адрес|address|место жительства|проживаю|фио|ф\.и\.о\.|"
    r"имя|name|дата рождения|date of birth|birthday|паспорт|снилс|инн)\b\.?\s*[:\-–—])"
    r".*$",
    re.IGNORECASE | re.MULTILINE,
)
_STREET = re.compile(
    r"\b(?:ул|улица|пр-т|проспект|пер|переулок|ш|шоссе|бул|бульвар|наб|набережная)\.?\s+"
    r"[^\n,]{2,40},?\s*(?:д\.?|дом)\s*\d+[^\n]*",
    re.IGNORECASE,
)
_CYR_WORD = r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?"
_FULL_NAME_3 = re.compile(
    rf"^\s*{_CYR_WORD}\s+{_CYR_WORD}\s+[А-ЯЁ][а-яё]+(?:вич|вна|чна|ична|оглы|кызы)\s*$"
)
_FULL_NAME_2 = re.compile(rf"^\s*{_CYR_WORD}\s+{_CYR_WORD}\s*$")
_HEADER_LINES = 5


def _phone_or_keep(match: re.Match[str]) -> str:
    candidate = match.group(0)
    digits = re.sub(r"\D", "", candidate)
    if not 10 <= len(digits) <= 13:
        return candidate
    starts_like_phone = candidate.startswith(("+", "(", "8", "7")) or len(digits) == 10
    return PLACEHOLDER if starts_like_phone else candidate


def _strip_header_name(text: str) -> str:
    """Drop a line that looks like a full name among the first non-empty lines."""
    lines = text.split("\n")
    seen = 0
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        seen += 1
        if _FULL_NAME_3.match(line) or _FULL_NAME_2.match(line):
            lines[index] = PLACEHOLDER
        if seen >= _HEADER_LINES:
            break
    return "\n".join(lines)


def strip_contacts(text: str) -> str:
    """Remove phones, emails, links, handles, addresses and the name from resume text."""
    text = _LABELLED_LINE.sub(lambda m: m.group("label") + " " + PLACEHOLDER, text)
    text = _EMAIL.sub(PLACEHOLDER, text)
    text = _URL.sub(PLACEHOLDER, text)
    text = _HANDLE.sub(PLACEHOLDER, text)
    text = _STREET.sub(PLACEHOLDER, text)
    text = _PHONE.sub(_phone_or_keep, text)
    text = _strip_header_name(text)
    return text
