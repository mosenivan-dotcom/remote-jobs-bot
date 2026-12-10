"""extract_vacancy eval: scoring of extractions against expected posts, and the runner.

Each post is cleaned like in production and sent to the LLM once (without the pre-filter, so
extraction is measured on every post). The remote metrics then apply the production
pipeline: pre-filter skip, quote check and the confidence threshold.
"""

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from app.core.vacancies import clean_post_text, is_showable, prefilter, verify_remote
from app.llm.client import LLMClient, LLMError
from app.llm.schemas import ExtractedVacancy, PostExtraction
from app.llm.tasks import EXTRACT_VACANCY_VERSION, extract_vacancy

DATASET = Path(__file__).parent / "extract_vacancy" / "cases.json"
MAX_CHARS = 4000
# Acceptance criteria of stage 2.
MIN_REMOTE_ACCURACY = 0.90
MAX_FALSE_REMOTE = 0.03
MIN_EXTRACTION = 0.85


@dataclass
class CaseResult:
    case: str
    extraction_ok: bool
    failures: list[str] = field(default_factory=list)
    # (expected remote, shown by the pipeline) per expected vacancy.
    remote: list[tuple[bool, bool]] = field(default_factory=list)
    error: str | None = None
    # The model's answer, kept in results so a rule change can be re-scored offline.
    answer: dict[str, Any] | None = None


def load_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads(DATASET.read_text(encoding="utf-8"))["cases"]
    return cases


def _matches(value: str | None, pattern: str) -> bool:
    folded = (value or "").casefold().replace("ё", "е")
    return any(alt.casefold().replace("ё", "е") in folded for alt in pattern.split("|"))


def _check_item(item: ExtractedVacancy, want: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if not _matches(item.title, want["title"]):
        failures.append(f"title {item.title!r} !~ {want['title']!r}")
    for key in ("salary_from", "salary_to"):
        if key in want and getattr(item, key) != want[key]:
            failures.append(f"{key} {getattr(item, key)} != {want[key]}")
    if "company" in want and not _matches(item.company, want["company"]):
        failures.append(f"company {item.company!r} !~ {want['company']!r}")
    if want.get("geo") and item.geo_restriction is None and item.remote_status == "remote":
        failures.append("geo_restriction missing")
    return failures


def score(
    case: dict[str, Any], text: str, extraction: PostExtraction | None, threshold: float
) -> CaseResult:
    """Score one post. extraction=None means the LLM call failed."""
    expected = case["expected"]
    wanted: list[dict[str, Any]] = expected["vacancies"]
    items = extraction.vacancies if extraction and extraction.is_vacancy_post else []
    skipped = prefilter(text) is not None

    failures: list[str] = []
    if extraction is None:
        failures.append("no answer")
    elif extraction.is_vacancy_post != expected["is_vacancy"]:
        failures.append(f"is_vacancy {extraction.is_vacancy_post} != {expected['is_vacancy']}")
    if len(items) != len(wanted):
        failures.append(f"{len(items)} vacancies, expected {len(wanted)}")

    remote: list[tuple[bool, bool]] = []
    for index, want in enumerate(wanted):
        item = items[index] if index < len(items) else None
        shown = False
        if item is not None:
            failures.extend(f"#{index + 1} {f}" for f in _check_item(item, want))
            verdict = verify_remote(
                item.remote_status, item.remote_confidence, item.remote_quote, text
            )
            shown = not skipped and is_showable(verdict.status, verdict.confidence, True, threshold)
        remote.append((want["remote"] == "remote", shown))
    # Extra vacancies the model invented beyond the expected ones count as wrongly shown.
    for item in items[len(wanted) :]:
        verdict = verify_remote(item.remote_status, item.remote_confidence, item.remote_quote, text)
        remote.append(
            (
                False,
                not skipped and is_showable(verdict.status, verdict.confidence, True, threshold),
            )
        )
    return CaseResult(
        case["id"],
        extraction_ok=not failures,
        failures=failures,
        remote=remote,
        answer=extraction.model_dump(mode="json") if extraction else None,
    )


def metrics(results: list[CaseResult]) -> dict[str, float]:
    pairs = [pair for result in results for pair in result.remote]
    negatives = [shown for truth, shown in pairs if not truth]
    return {
        "extraction": sum(r.extraction_ok for r in results) / len(results),
        "remote_accuracy": sum(truth == shown for truth, shown in pairs) / len(pairs),
        "false_remote": sum(negatives) / len(negatives) if negatives else 0.0,
        "vacancies": len(pairs),
        "non_remote": len(negatives),
    }


def passed(report: dict[str, Any]) -> bool:
    m = report["metrics"]
    return bool(
        m["extraction"] >= MIN_EXTRACTION
        and m["remote_accuracy"] >= MIN_REMOTE_ACCURACY
        and m["false_remote"] <= MAX_FALSE_REMOTE
    )


async def run(client: LLMClient, threshold: float) -> list[CaseResult]:
    results: list[CaseResult] = []
    for case in load_cases():
        text = clean_post_text(case["text"], MAX_CHARS)
        try:
            extraction = await extract_vacancy(client, text, case["channel"])
        except LLMError as exc:
            result = score(case, text, None, threshold)
            result.error = str(exc)
            results.append(result)
            continue
        results.append(score(case, text, extraction, threshold))
    return results


def summary(results: list[CaseResult], model: str, threshold: float) -> dict[str, Any]:
    return {
        "task": "extract_vacancy",
        "prompt_version": EXTRACT_VACANCY_VERSION,
        "model": model,
        "threshold": threshold,
        "date": date.today().isoformat(),
        "metrics": metrics(results),
        "cases": [
            {
                "case": r.case,
                "ok": r.extraction_ok,
                "failures": r.failures,
                "error": r.error,
                "answer": r.answer,
            }
            for r in results
        ],
    }
