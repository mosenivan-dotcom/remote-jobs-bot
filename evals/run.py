"""Run LLM evals with the configured provider: `make evals` (needs GROQ_API_KEY in .env).

Results go to evals/results/<task>-<prompt>-<model>-<date>.json and are compared with the
previous result for the same task, so a prompt or model change is judged on numbers.
"""

import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.llm.client import build_llm_client
from evals import parse_resume_eval

RESULTS = Path(__file__).parent / "results"


def _previous(task: str) -> dict[str, Any] | None:
    files = sorted(RESULTS.glob(f"{task}-*.json"), key=lambda path: path.stat().st_mtime)
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


async def main() -> int:
    settings = get_settings()
    client = build_llm_client(settings)
    previous = _previous("parse_resume")

    results = await parse_resume_eval.run(client)
    report = parse_resume_eval.summary(results, settings.llm_model)

    for result in results:
        mark = "PASS" if result.passed else "FAIL"
        details = result.error or "; ".join(result.failures)
        print(f"{mark}  {result.case}  {details}")
    print(f"\nparse_resume: {report['passed']}/{report['total']} (need >= 8/10)")
    if previous is not None:
        print(
            f"previous: {previous['passed']}/{previous['total']} "
            f"(model {previous['model']}, prompt {previous['prompt_version']}, {previous['date']})"
        )

    RESULTS.mkdir(exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9.]+", "_", settings.llm_model)
    name = f"parse_resume-{report['prompt_version']}-{slug}-{report['date']}.json"
    (RESULTS / name).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"saved evals/results/{name}")
    return 0 if report["passed"] >= parse_resume_eval.PASS_THRESHOLD else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
