"""Removal of contacts and identifying details from resume text.

Runs before the text is stored or sent to an LLM. Heuristic by nature: it errs on
the side of removing too much (a lost phone-like number is cheaper than a leaked one).
"""

import re

PLACEHOLDER = "[скрыто]"

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.UNICODE)
# "ivan (at) mail (dot) ru", "ivan[собака]mail.ru"
_EMAIL_OBFUSCATED = re.compile(
    r"[\w.+-]+\s*[(\[{]\s*(?:at|собака)\s*[)\]}]\s*[\w-]+"
    r"(?:\s*(?:[(\[{]\s*(?:dot|точка)\s*[)\]}]|\.)\s*[\w-]+)+",
    re.IGNORECASE,
)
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
# Street name followed by a house number, with or without "д."/"дом".
_STREET = re.compile(
    r"\b(?:ул|улица|пр-т|просп|проспект|пер|переулок|шоссе|бул|бульвар|наб|набережная|"
    r"мкр|микрорайон)\.?\s+[А-ЯЁA-Z0-9][^\n,]{0,40}?,?\s*(?:д\.?|дом)?\s*\d+[^\n]*",
    re.IGNORECASE,
)
_APARTMENT = re.compile(r"\b(?:кв|квартира)\.?\s*\d+", re.IGNORECASE)
_CYR_WORD = r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?"
_LAT_WORD = r"[A-Z][a-z]+(?:-[A-Z][a-z]+)?"
_FULL_NAME_3 = re.compile(
    rf"^{_CYR_WORD}\s+{_CYR_WORD}\s+[А-ЯЁ][а-яё]+(?:вич|вна|чна|ична|оглы|кызы)$"
)
_FULL_NAME_2 = re.compile(rf"^{_CYR_WORD}\s+{_CYR_WORD}$")
# "John Smith", "Alexey K."
_LATIN_NAME = re.compile(rf"^{_LAT_WORD}\s+(?:[A-Z]\.|{_LAT_WORD})$")
_SEGMENT_SPLIT = re.compile(r"\s+[—–-]\s+|\s*[|,]\s*")
# Capitalized words that make a header line a job title, not a name.
_TITLE_WORDS = frozenset(
    [
        "developer",
        "engineer",
        "manager",
        "designer",
        "analyst",
        "senior",
        "junior",
        "middle",
        "lead",
        "head",
        "chief",
        "product",
        "project",
        "data",
        "python",
        "java",
        "frontend",
        "backend",
        "fullstack",
        "devops",
        "qa",
        "teacher",
        "tutor",
        "accountant",
        "recruiter",
        "copywriter",
        "editor",
        "specialist",
        "consultant",
        "director",
        "marketing",
        "sales",
        "support",
        "operator",
        "resume",
        "cv",
        "summary",
        "experience",
        "skills",
        "резюме",
        "разработчик",
        "программист",
        "инженер",
        "менеджер",
        "дизайнер",
        "аналитик",
        "руководитель",
        "директор",
        "специалист",
        "преподаватель",
        "учитель",
        "репетитор",
        "бухгалтер",
        "рекрутер",
        "копирайтер",
        "редактор",
        "маркетолог",
        "юрист",
        "оператор",
        "главный",
        "ведущий",
        "старший",
        "младший",
        "опыт",
        "навыки",
        "продажам",
        "продаж",
        "проектов",
    ]
)
_HEADER_LINES = 5


def _phone_or_keep(match: re.Match[str]) -> str:
    candidate = match.group(0)
    digits = re.sub(r"\D", "", candidate)
    if not 10 <= len(digits) <= 13:
        return candidate
    starts_like_phone = candidate.startswith(("+", "(", "8", "7")) or len(digits) == 10
    return PLACEHOLDER if starts_like_phone else candidate


def _looks_like_name(segment: str) -> bool:
    candidate = segment.strip()
    if candidate.isupper():  # "ИВАНОВ ИВАН ИВАНОВИЧ"
        candidate = candidate.title()
    if any(word.casefold().strip(".") in _TITLE_WORDS for word in candidate.split()):
        return False
    return bool(
        _FULL_NAME_3.match(candidate)
        or _FULL_NAME_2.match(candidate)
        or _LATIN_NAME.match(candidate)
    )


def _strip_name_in_line(line: str) -> str:
    """Replace a name that is the whole line or one of its dash/comma-separated parts."""
    parts = _SEGMENT_SPLIT.split(line.strip())
    for part in parts:
        if part and _looks_like_name(part):
            return line.replace(part, PLACEHOLDER, 1)
    return line


def _strip_header_name(text: str) -> str:
    """Drop a full name among the first non-empty lines."""
    lines = text.split("\n")
    seen = 0
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        seen += 1
        lines[index] = _strip_name_in_line(line)
        if seen >= _HEADER_LINES:
            break
    return "\n".join(lines)


def strip_contacts(text: str, strip_names: bool = True) -> str:
    """Remove phones, emails, links, handles, addresses and the name from resume text.

    strip_names=False skips the header-name heuristic: for short user input such as a
    skills list, where "Adobe Photoshop" would look like a Latin name.
    """
    text = _LABELLED_LINE.sub(lambda m: m.group("label") + " " + PLACEHOLDER, text)
    text = _EMAIL.sub(PLACEHOLDER, text)
    text = _EMAIL_OBFUSCATED.sub(PLACEHOLDER, text)
    text = _URL.sub(PLACEHOLDER, text)
    text = _HANDLE.sub(PLACEHOLDER, text)
    text = _STREET.sub(PLACEHOLDER, text)
    text = _APARTMENT.sub(PLACEHOLDER, text)
    text = _PHONE.sub(_phone_or_keep, text)
    if strip_names:
        text = _strip_header_name(text)
    return text
