"""Every agent reads the same guidelines, and the docs publish that exact text."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from agent_forge.agent.guidelines import AGENT_GUIDELINES, format_guidelines
from agent_forge.agent.prompts import build_hosted_system_prompt, build_system_prompt
from agent_forge.super_agent.supervisor import build_supervisor_prompt

_PAGE = Path(__file__).parents[2] / "docs" / "features" / "agent-guidelines.md"


def test_every_agent_prompt_has_the_guidelines_once(tmp_path: Path) -> None:
    prompts = {
        "default": build_system_prompt("Fix it", []),
        "task-neutral": build_system_prompt("Fix it", [], task_guidance="You sort files."),
        "hosted": build_hosted_system_prompt("Fix it", []),
        "supervisor": build_supervisor_prompt(tmp_path),
    }
    counts = {name: prompt.count(AGENT_GUIDELINES) for name, prompt in prompts.items()}
    assert counts == dict.fromkeys(prompts, 1)


def test_the_guidelines_end_with_the_start_date() -> None:
    text = format_guidelines(date(2026, 12, 23))
    assert text.startswith(AGENT_GUIDELINES)
    assert text.endswith("This conversation started on 2026-12-23.")


def test_the_docs_page_publishes_the_exact_text() -> None:
    page = _PAGE.read_text(encoding="utf-8")
    published = page.split("<!-- guidelines:start -->\n```text\n")[1]
    published = published.split("\n```\n<!-- guidelines:end -->")[0]
    assert published == AGENT_GUIDELINES
