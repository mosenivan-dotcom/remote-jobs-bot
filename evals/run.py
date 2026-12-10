"""Run LLM evals with the configured provider (needs GROQ_API_KEY in .env).

`make evals` runs every task; `python -m evals.run extract_vacancy` runs one.
Results go to evals/results/<task>-<prompt>-<model>-<date>.json and are compared with the
previous result for the same task, so a prompt or model change is judged on numbers.
"""

import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.llm.client import build_llm_client
from evals import extract_vacancy_eval, parse_resume_eval, rank_eval

RESULTS = Path(__file__).parent / "results"
TASKS = ("parse_resume", "extract_vacancy", "rank")


def _previous(task: str) -> dict[str, Any] | None:
    files = sorted(RESULTS.glob(f"{task}-*.json"), key=lambda path: path.stat().st_mtime)
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def _save(task: str, report: dict[str, Any], model: str) -> None:
    RESULTS.mkdir(exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9.]+", "_", model)
    name = f"{task}-{report['prompt_version']}-{slug}-{report['date']}.json"
    (RESULTS / name).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"saved evals/results/{name}")


async def run_parse_resume(settings: Settings) -> bool:
    client = build_llm_client(settings)
    previous = _previous("parse_resume")
    results = await parse_resume_eval.run(client)
    report = parse_resume_eval.summary(results, client.model)
    for result in results:
        mark = "PASS" if result.passed else "FAIL"
        print(f"{mark}  {result.case}  {result.error or '; '.join(result.failures)}")
    print(f"\nparse_resume: {report['passed']}/{report['total']} (need >= 8/10)")
    if previous is not None:
        print(
            f"previous: {previous['passed']}/{previous['total']} "
            f"(model {previous['model']}, prompt {previous['prompt_version']}, {previous['date']})"
        )
    _save("parse_resume", report, client.model)
    return bool(report["passed"] >= parse_resume_eval.PASS_THRESHOLD)


async def run_extract_vacancy(settings: Settings) -> bool:
    client = build_llm_client(settings, model=settings.llm_extract_model or None)
    threshold = settings.remote_confidence_threshold
    previous = _previous("extract_vacancy")
    results = await extract_vacancy_eval.run(client, threshold)
    report = extract_vacancy_eval.summary(results, client.model, threshold)
    for result in results:
        mark = "PASS" if result.extraction_ok else "FAIL"
        print(f"{mark}  {result.case}  {result.error or '; '.join(result.failures)}")
    m = report["metrics"]
    print(
        f"\nextract_vacancy ({client.model}): extraction {m['extraction']:.0%} (need >= 85%), "
        f"remote accuracy {m['remote_accuracy']:.0%} (need >= 90%), "
        f"false remote {m['false_remote']:.0%} of {m['non_remote']} (need <= 3%)"
    )
    if previous is not None:
        p = previous["metrics"]
        print(
            f"previous: extraction {p['extraction']:.0%}, accuracy {p['remote_accuracy']:.0%}, "
            f"false remote {p['false_remote']:.0%} "
            f"(model {previous['model']}, prompt {previous['prompt_version']}, {previous['date']})"
        )
    _save("extract_vacancy", report, client.model)
    return extract_vacancy_eval.passed(report)


async def run_rank(settings: Settings) -> bool:
    client = build_llm_client(
        settings,
        model=settings.llm_rank_model or None,
        reasoning_effort=settings.llm_rank_reasoning_effort or None,
    )
    min_score = settings.rank_min_score
    previous = _previous("rank")
    results = await rank_eval.run(client, min_score)
    report = rank_eval.summary(results, client.model, min_score)
    for result in results:
        mark = "PASS" if result.precision >= rank_eval.MIN_PRECISION else "FAIL"
        print(
            f"{mark}  {result.case}  top-5 relevant {result.precision:.0%}, "
            f"missed {result.missed}, false shown {result.false_shown}"
            + (f"  {result.error}" if result.error else "")
        )
    m = report["metrics"]
    print(
        f"\nrank ({client.model}): precision@5 {m['precision_at_5']:.0%} (need >= 80%), "
        f"worst {m['worst_precision']:.0%}, missed {m['missed']}, false shown {m['false_shown']}, "
        f"bad reasons {m['bad_reasons']}, unscored {m['unscored']}"
    )
    if previous is not None:
        p = previous["metrics"]
        print(
            f"previous: precision@5 {p['precision_at_5']:.0%}, missed {p['missed']}, "
            f"false shown {p['false_shown']} "
            f"(model {previous['model']}, prompt {previous['prompt_version']}, {previous['date']})"
        )
    _save("rank", report, client.model)
    return rank_eval.passed(report)


async def main(tasks: list[str]) -> int:
    settings = get_settings()
    runners = {
        "parse_resume": run_parse_resume,
        "extract_vacancy": run_extract_vacancy,
        "rank": run_rank,
    }
    ok = True
    for task in tasks:
        ok = await runners[task](settings) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    selected = sys.argv[1:] or list(TASKS)
    unknown = set(selected) - set(TASKS)
    if unknown:
        sys.exit(f"unknown task(s): {', '.join(sorted(unknown))}; choose from {', '.join(TASKS)}")
    sys.exit(asyncio.run(main(selected)))
