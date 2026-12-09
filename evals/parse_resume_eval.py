"""parse_resume eval: scoring of a profile against expected checks, and the runner."""

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from app.llm.client import LLMClient, LLMError
from app.llm.schemas import Profile
from app.llm.tasks import PARSE_RESUME_VERSION, parse_resume
from app.resume.contacts import strip_contacts
from app.resume.extract import normalize_text

DATASET = Path(__file__).parent / "parse_resume"
# Experience "по настоящее время" is counted up to this date, so results are reproducible.
EVAL_TODAY = date(2026, 12, 9)
SKILLS_RECALL = 0.75
PASS_THRESHOLD = 8  # of 10, acceptance criterion of stage 1


@dataclass
class CaseResult:
    case: str
    passed: bool
    failures: list[str] = field(default_factory=list)
    error: str | None = None


def _matches(value: str, pattern: str) -> bool:
    folded = value.casefold()
    return any(alt.casefold() in folded for alt in pattern.split("|"))


def _found(values: list[str], pattern: str) -> bool:
    return any(_matches(value, pattern) for value in values)


def score(profile: Profile, expected: dict[str, Any]) -> list[str]:
    """Return failed checks; an empty list means the profile is correct."""
    failures: list[str] = []
    for key, want in expected.items():
        if key == "roles":
            if not _found(profile.roles, want):
                failures.append(f"roles {profile.roles} do not match {want!r}")
        elif key == "level":
            if profile.level not in want:
                failures.append(f"level {profile.level} not in {want}")
        elif key == "experience":
            low, high = want
            years = profile.experience_years
            if years is None or not low <= years <= high:
                failures.append(f"experience {years} not in [{low}, {high}]")
        elif key == "skills":
            found = [item for item in want if _found(profile.skills, item)]
            if want and len(found) / len(want) < SKILLS_RECALL:
                missing = sorted(set(want) - set(found))
                failures.append(f"skills missing {missing}")
        elif key == "languages":
            missing = [item for item in want if not _found(profile.languages, item)]
            if missing:
                failures.append(f"languages missing {missing}")
        else:
            actual = getattr(profile, key)
            if actual != want:
                failures.append(f"{key} {actual!r} != {want!r}")
    return failures


def load_cases() -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    texts = {
        path.stem: path.read_text(encoding="utf-8")
        for path in sorted((DATASET / "cases").glob("*.txt"))
    }
    expected = json.loads((DATASET / "expected.json").read_text(encoding="utf-8"))
    expected.pop("_format", None)
    return texts, expected


def prepare(text: str) -> str:
    """Same preprocessing as in production: normalize and strip contacts."""
    return strip_contacts(normalize_text(text))


async def run(client: LLMClient) -> list[CaseResult]:
    texts, expected = load_cases()
    results: list[CaseResult] = []
    for case, text in texts.items():
        try:
            profile = await parse_resume(client, prepare(text), today=EVAL_TODAY)
        except LLMError as exc:
            results.append(CaseResult(case, passed=False, error=str(exc)))
            continue
        failures = score(profile, expected[case])
        results.append(CaseResult(case, passed=not failures, failures=failures))
    return results


def summary(results: list[CaseResult], model: str) -> dict[str, Any]:
    return {
        "task": "parse_resume",
        "prompt_version": PARSE_RESUME_VERSION,
        "model": model,
        "date": date.today().isoformat(),
        "passed": sum(result.passed for result in results),
        "total": len(results),
        "cases": [result.__dict__ for result in results],
    }
