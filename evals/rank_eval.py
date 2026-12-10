"""rank eval: synthetic profiles with labeled vacancies, one LLM call per profile.

Each profile has 10 vacancies (5 relevant, 5 near misses) shuffled with a fixed seed, so the
model cannot rely on the order. The digest takes the 5 best scores, as in production.
"""

import json
import random
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from app.llm.client import LLMClient, LLMError
from app.llm.schemas import Profile
from app.llm.tasks import RANK_VERSION, RankVacancy, rank

DATASET = Path(__file__).parent / "rank" / "cases.json"
TOP = 5
MAX_REASON = 200
# Acceptance of stage 3: at least 4 of 5 shown vacancies are relevant.
MIN_PRECISION = 0.8


@dataclass
class CaseResult:
    case: str
    precision: float
    # Relevant vacancies scored below the show threshold, and irrelevant ones above it.
    missed: int = 0
    false_shown: int = 0
    bad_reasons: int = 0
    unscored: int = 0
    error: str | None = None
    scores: list[dict[str, Any]] = field(default_factory=list)


def load_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads(DATASET.read_text(encoding="utf-8"))["cases"]
    return cases


def shuffled(case: dict[str, Any]) -> list[dict[str, Any]]:
    items = list(case["vacancies"])
    random.Random(case["id"]).shuffle(items)  # noqa: S311 - a fixed order, not security
    return items


def to_rank_input(item: dict[str, Any]) -> RankVacancy:
    return RankVacancy(
        title=item["title"],
        company=item.get("company"),
        description=item.get("description", ""),
        salary_from=item.get("salary_from"),
        salary_to=item.get("salary_to"),
        currency=item.get("currency"),
        experience_level=item.get("experience_level"),
        employment_type=item.get("employment_type"),
        skills=item.get("skills", []),
    )


def score(
    case_id: str,
    items: list[dict[str, Any]],
    answers: dict[int, tuple[int, str]],
    min_score: int,
) -> CaseResult:
    """answers: index in `items` -> (score, reason); a missing index counts as score 0."""
    ranked = sorted(range(len(items)), key=lambda i: (-answers.get(i, (0, ""))[0], i))
    shown = [i for i in ranked[:TOP] if answers.get(i, (0, ""))[0] >= min_score]
    result = CaseResult(case_id, precision=sum(items[i]["relevant"] for i in shown) / TOP)
    for index, item in enumerate(items):
        value, reason = answers.get(index, (0, ""))
        if index not in answers:
            result.unscored += 1
        elif not reason or len(reason) > MAX_REASON or not any("а" <= c <= "я" for c in reason):
            result.bad_reasons += 1
        if item["relevant"] and value < min_score:
            result.missed += 1
        if not item["relevant"] and value >= min_score:
            result.false_shown += 1
        result.scores.append(
            {"title": item["title"], "relevant": item["relevant"], "score": value, "reason": reason}
        )
    return result


def metrics(results: list[CaseResult]) -> dict[str, float]:
    return {
        "precision_at_5": sum(r.precision for r in results) / len(results),
        "worst_precision": min(r.precision for r in results),
        "missed": sum(r.missed for r in results),
        "false_shown": sum(r.false_shown for r in results),
        "bad_reasons": sum(r.bad_reasons for r in results),
        "unscored": sum(r.unscored for r in results),
    }


def passed(report: dict[str, Any]) -> bool:
    m = report["metrics"]
    return bool(m["precision_at_5"] >= MIN_PRECISION and m["unscored"] == 0)


async def run(client: LLMClient, min_score: int) -> list[CaseResult]:
    results: list[CaseResult] = []
    for case in load_cases():
        items = shuffled(case)
        profile = Profile.model_validate(case["profile"])
        try:
            answers = await rank(client, profile, [to_rank_input(item) for item in items])
        except LLMError as exc:
            result = score(case["id"], items, {}, min_score)
            result.error = str(exc)
            results.append(result)
            continue
        results.append(
            score(
                case["id"],
                items,
                {i: (a.score, a.reason) for i, a in answers.items()},
                min_score,
            )
        )
    return results


def summary(results: list[CaseResult], model: str, min_score: int) -> dict[str, Any]:
    return {
        "task": "rank",
        "prompt_version": RANK_VERSION,
        "model": model,
        "min_score": min_score,
        "date": date.today().isoformat(),
        "metrics": metrics(results),
        "cases": [
            {
                "case": r.case,
                "precision": r.precision,
                "missed": r.missed,
                "false_shown": r.false_shown,
                "error": r.error,
                "scores": r.scores,
            }
            for r in results
        ],
    }
