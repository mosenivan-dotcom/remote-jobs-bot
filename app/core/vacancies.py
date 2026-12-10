"""Vacancy rules that do not depend on a source: post cleaning, the cheap pre-filter before
the LLM, the remote-quote check and the single "can this vacancy be shown" rule.
"""

import hashlib
import re
from dataclasses import dataclass

from app.resume.contacts import PLACEHOLDER, strip_contacts

MIN_POST_CHARS = 80

# Any of these makes a post worth an LLM call: the post may describe a remote job.
_REMOTE_MARKERS = re.compile(
    r"удал[её]н|удаленк|удалёнк|дистанц|remote|из дома|на дому|home ?office|хоум ?офис|"
    r"из любой точки|любой город|любой стран|в любом городе|online|онлайн|work from home|wfh|"
    r"фриланс|freelance|#удал",
    re.IGNORECASE,
)
# Explicit on-site or hybrid format. Without remote markers such posts are skipped.
_OFFICE_MARKERS = re.compile(
    r"гибрид|hybrid|в офисе|офис[ауе]?\b|on-?site|onsite|на территории|"
    r"адрес работы|место работы\s*[:\-–—]",
    re.IGNORECASE,
)
_SPACES = re.compile(r"[ \t ]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_QUOTE_NOISE = re.compile(r"[\s\"'«»“”„`*_~|]+")
_ELLIPSIS = re.compile(r"\.{3,}|…")
MIN_QUOTE_PART = 5
UNVERIFIED_REMOTE_CONFIDENCE = 0.5
IMPLIED_REMOTE_CONFIDENCE = 0.7
# On-site duties inside the remote quote itself ("удалённо + командировки до 40%"): doubt.
_QUOTE_ONSITE = re.compile(
    r"командиров|выезд|гибрид|hybrid|on-?site|"
    r"\d+ (?:дн[яей]|раза?) в (?:неделю|месяц)[^.\n]{0,20}офис|офис[^.\n]{0,20}\d+ (?:дн|раз)",
    re.IGNORECASE,
)
_HASHTAG = re.compile(r"#\w+")


def clean_post_text(text: str, max_chars: int) -> str:
    """Remove contacts and links, squash whitespace and cut the post to max_chars."""
    cleaned = strip_contacts(text, strip_names=False)
    lines = [_SPACES.sub(" ", line).strip() for line in cleaned.replace("\r", "").split("\n")]
    cleaned = _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rsplit(" ", 1)[0] + " …"
    return cleaned


def prefilter(text: str) -> str | None:
    """Return a skip reason if the post cannot hold a remote vacancy, else None.

    Only ever skips: a skipped post is never shown, so a wrong skip loses a vacancy
    but can never put a non-remote one in front of a user.
    """
    meaningful = text.replace(PLACEHOLDER, " ")
    if len(" ".join(meaningful.split())) < MIN_POST_CHARS:
        return "too_short"
    if _REMOTE_MARKERS.search(meaningful):
        return None
    if _OFFICE_MARKERS.search(meaningful):
        return "office_or_hybrid"
    return "no_remote_marker"


def _normalize_for_quote(text: str) -> str:
    return _QUOTE_NOISE.sub(" ", text.casefold().replace("ё", "е")).strip()


def quote_in_text(quote: str | None, text: str) -> bool:
    """True if the quote (parts split by an ellipsis) appears verbatim in the text."""
    if not quote:
        return False
    haystack = _normalize_for_quote(text)
    parts = [_normalize_for_quote(part) for part in _ELLIPSIS.split(quote)]
    parts = [part for part in parts if len(part) >= MIN_QUOTE_PART]
    return bool(parts) and all(part in haystack for part in parts)


@dataclass(frozen=True)
class RemoteVerdict:
    status: str
    confidence: float


def verify_remote(status: str, confidence: float, quote: str | None, text: str) -> RemoteVerdict:
    """A "remote" verdict must be backed by a quote that is in the post and says "remote".

    No such quote: "unclear" with low confidence. A quote whose only remote signal is a
    hashtag (or none at all), or that itself mentions trips or office days, means remote is
    implied or doubtful: confidence is capped below the showing threshold. Doubt means we
    do not show it.
    """
    if status != "remote":
        return RemoteVerdict(status, confidence)
    if not quote or not quote_in_text(quote, text):
        return RemoteVerdict("unclear", min(confidence, UNVERIFIED_REMOTE_CONFIDENCE))
    if not _REMOTE_MARKERS.search(_HASHTAG.sub(" ", quote)) or _QUOTE_ONSITE.search(quote):
        return RemoteVerdict("remote", min(confidence, IMPLIED_REMOTE_CONFIDENCE))
    return RemoteVerdict(status, confidence)


def is_showable(
    remote_status: str, remote_confidence: float, is_active: bool, threshold: float
) -> bool:
    """The only rule for showing a vacancy: active, remote and confident enough."""
    return is_active and remote_status == "remote" and remote_confidence >= threshold


def _normalize_key_part(value: str | None) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", (value or "").casefold().replace("ё", "е")).split())


def dedup_key(
    title: str, company: str | None, salary_from: int | None, salary_to: int | None
) -> str:
    """Hash of normalized title, company and salary range (fuzzy checks come in stage 4)."""
    parts = [
        _normalize_key_part(title),
        _normalize_key_part(company),
        str(salary_from or ""),
        str(salary_to or ""),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def post_url(channel: str, message_id: int) -> str:
    return f"https://t.me/{channel.lstrip('@')}/{message_id}"
