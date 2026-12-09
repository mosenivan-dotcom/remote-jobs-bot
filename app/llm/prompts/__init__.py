"""Versioned prompt files: <task>.v<N>.md, system part and user part split by '---user---'."""

import re
from dataclasses import dataclass
from pathlib import Path

PROMPTS_DIR = Path(__file__).parent
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")
USER_SEPARATOR = "\n---user---\n"


@dataclass(frozen=True)
class Prompt:
    task: str
    version: str
    system: str
    user: str

    def render(self, **variables: str) -> tuple[str, str]:
        """Substitute {{name}} placeholders in one pass, so inserted text is never re-scanned."""

        def fill(text: str) -> str:
            return _PLACEHOLDER.sub(lambda m: variables.get(m.group(1), m.group(0)), text)

        return fill(self.system), fill(self.user)


def load_prompt(task: str, version: str) -> Prompt:
    """Load prompts/<task>.<version>.md."""
    text = (PROMPTS_DIR / f"{task}.{version}.md").read_text(encoding="utf-8")
    system, separator, user = text.partition(USER_SEPARATOR)
    if not separator:
        raise ValueError(f"prompt {task}.{version} has no user part")
    return Prompt(task=task, version=version, system=system.strip(), user=user.strip())
