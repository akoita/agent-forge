"""The title and description of the pull request that a thread opens.

The description says what changed and why in the words of the worker's report,
and how the change was checked in Agent Forge's own words. The report is
untrusted: the worker read files that anyone may have written. So it cannot
notify people, close issues, load pictures or hide text on GitHub, and it comes
after the check line, which it cannot cover or restyle.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_forge.agent.private_details import without_private_details
from agent_forge.orchestration.super_agent_work import (
    CHECK_TIMED_OUT_REASON,
    REPORTED_PROBLEMS_KEY,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_forge.orchestration.super_agent import Ticket

MAX_TITLE = 250
MAX_BODY = 60_000
"""GitHub refuses a longer title or description."""

_MAX_REPORT = 20_000

_CODE = re.compile(r"((?<![\\`])(`+)(?!`).*?(?<!`)\2(?!`))", re.DOTALL)
_MENTION = re.compile(r"(?<![\w/`.@])@[A-Za-z0-9][\w-]*(?:/[\w.-]+)?")
_CLOSES = re.compile(
    r"\b(close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b(\s*:?\s+)"
    r"((?:[\w.-]+/[\w.-]+)?#\d+|GH-\d+|https?://github\.com/\S+?/(?:issues|pull)/\d+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PullRequestText:
    """What a pull request says, ready to post."""

    title: str
    body: str


def pull_request_text(
    ticket: Ticket, *, report: str, project_folder: str | Path
) -> PullRequestText:
    """Describe *ticket*'s change for the people who review it on GitHub.

    Args:
        ticket: The thread whose committed work the pull request brings.
        report: The worker's last message, or empty when it left none.
        project_folder: The user's folder, whose path must not be posted.
    """
    sections = [_check_line(ticket)]
    shown = _harmless(report)
    if shown:
        sections.append(f"## What changed\n\n{shown}")
    else:
        sections.append("The thread left no report. The commits show what changed.")
    problems = _problems(ticket.metadata.get(REPORTED_PROBLEMS_KEY) or [])
    if problems:
        sections.append(f"## Problems the agent reported\n\n{problems}")
    sections.append(f"---\nOpened by the Agent Forge Super-Agent ({ticket.ticket_id}).")
    return PullRequestText(
        title=_one_line(without_private_details(ticket.title, project_folder=project_folder)),
        body=without_private_details("\n\n".join(sections), project_folder=project_folder),
    )


def _check_line(ticket: Ticket) -> str:
    """How the change was checked, from what Agent Forge recorded and not from the report."""
    reason = ticket.metadata.get("verification_reason")
    if reason == "verified":
        return f"**Check:** {ticket.verification_summary or 'passed.'}"
    if reason == CHECK_TIMED_OUT_REASON:
        return "**Check:** it did not finish in time, so this change is not checked."
    if reason == "check_failed":
        return f"**Check:** {ticket.verification_summary or 'failed.'}"
    return "**Check:** none ran on this change."


def _problems(problems: Sequence[dict[str, Any]]) -> str:
    details = [" ".join(str(item.get("detail") or "").split()) for item in problems]
    return "\n".join(f"- {_harmless(detail)}" for detail in details if detail)


def _one_line(title: str) -> str:
    return _without_hidden(" ".join(title.split()))[:MAX_TITLE]


def _harmless(text: str) -> str:
    """Return the worker's Markdown without what would act on GitHub or hide from a reader."""
    text = _without_hidden(text).strip()
    if len(text) > _MAX_REPORT:
        text = f"{text[:_MAX_REPORT]}\n\n(The rest of the report was cut.)"
    parts: list[str] = []
    end = 0
    for code in _CODE.finditer(text):
        parts += [_harmless_prose(text[end : code.start()]), code.group(0)]
        end = code.end()
    parts.append(_harmless_prose(text[end:]))
    # Also where the text only looks like code: a comment would hide what follows it.
    return "".join(parts).replace("<!--", "&lt;!--")


def _harmless_prose(text: str) -> str:
    text = text.replace("<", "&lt;").replace("![", "[")
    text = _CLOSES.sub(r"\1\2`\3`", text)
    return _MENTION.sub(lambda match: f"`{match.group(0)}`", text)


def _without_hidden(text: str) -> str:
    """Drop invisible and control characters, which can hide or reorder text."""
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf"))


__all__ = ["MAX_BODY", "MAX_TITLE", "PullRequestText", "pull_request_text"]
