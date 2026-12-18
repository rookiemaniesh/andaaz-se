"""Versioned prompts for the understanding stages.

Each prompt lives in ``<name>.<version>.md`` next to this module. The prompt ID recorded on model
results is ``<name>.<version>``; bump the version (new file) whenever wording changes meaning, so
recorded fixtures and evaluation results stay attributable.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PROMPT_DIR = Path(__file__).parent


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    text: str

    @property
    def id(self) -> str:
        return f"{self.name}.{self.version}"


@lru_cache(maxsize=32)
def load_prompt(name: str, version: str = "v1") -> Prompt:
    path = PROMPT_DIR / f"{name}.{version}.md"
    if not path.is_file():
        raise FileNotFoundError(f"prompt not found: {path.name}")
    return Prompt(name=name, version=version, text=path.read_text(encoding="utf-8").strip())


def available_prompts() -> list[str]:
    return sorted(p.name.removesuffix(".md") for p in PROMPT_DIR.glob("*.md"))
