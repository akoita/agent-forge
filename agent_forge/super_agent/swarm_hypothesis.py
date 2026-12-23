"""Hypothesis swarms: investigators each test one explanation of a failure.

A ``hypothesis`` swarm (RFC-007, issue #398) looks into an unclear failure.
Each member gets one hypothesis about its cause and runs in a throwaway
worktree with read-only tools plus ``run_shell`` in its sandbox, so it can run
tests to gather evidence. It ends with a verdict as JSON: ``supported``,
``rejected`` or ``inconclusive``. The hypotheses that were supported can then
become one fix thread.

This module holds the prompts, the parsing and the report; the swarm runtime
starts the members and calls it.
"""

from __future__ import annotations

from typing import Any

from agent_forge.super_agent.swarm_review import _clip, _json_block

VERDICTS = ("supported", "rejected", "inconclusive")

INVESTIGATOR_TEMPLATE = """\
Problem: {goal}

Your hypothesis: {hypothesis}
{extra}
Test only this hypothesis. Read the code, and run commands such as the tests \
in your sandbox to get evidence for or against it. Do not fix anything: your \
changes are discarded. Decide "supported" only when what you ran or read \
shows this is the cause, "rejected" when it shows it is not, and \
"inconclusive" otherwise. End your reply with one JSON block and nothing after it:
```json
{{"verdict": "supported", "evidence": "what you ran or read, and what it showed", \
"fix": "the change that would fix it, if supported"}}
```"""


def investigator_instructions(goal: str, hypothesis: str, extra: str = "") -> str:
    """Instructions for one investigator: the problem, its hypothesis, and the reply format."""
    more = f"\n{extra.strip()}\n" if extra.strip() else ""
    return INVESTIGATOR_TEMPLATE.format(
        goal=goal.strip(), hypothesis=hypothesis.strip(), extra=more
    )


def parse_hypothesis_verdict(text: str) -> dict[str, str] | None:
    """Read an investigator's verdict from the JSON block at the end of its reply.

    Returns:
        ``verdict``, ``evidence`` and ``fix``, or ``None`` when the reply has no
        readable verdict.
    """
    data = _json_block(text)
    if not isinstance(data, dict):
        return None
    verdict = str(data.get("verdict") or "").strip().lower()
    if verdict not in VERDICTS:
        return None
    return {
        "verdict": verdict,
        "evidence": _clip(data.get("evidence"), 1_200),
        "fix": _clip(data.get("fix")),
    }


def hypothesis_detail(rows: list[dict[str, Any]]) -> str:
    """One line on the outcome, for the swarm's detail."""
    held = [r for r in rows if r.get("verdict") == "supported"]
    if held:
        names = ", ".join(r["title"] for r in held)
        return f"{len(held)} of {len(rows)} hypotheses held up: {names}."
    rejected = sum(1 for r in rows if r.get("verdict") == "rejected")
    if rejected == len(rows):
        return "Every hypothesis was rejected. Try other explanations."
    return "No hypothesis held up; some were inconclusive."


def hypothesis_fix_instructions(goal: str, rows: list[dict[str, Any]]) -> str:
    """Instructions for one thread that fixes the cause the investigators found."""
    lines = [f"Fix this problem: {goal.strip()}", "", "Investigators found the cause:"]
    for i, row in enumerate(rows, start=1):
        lines.append(f"{i}. {row['hypothesis']}")
        if row.get("evidence"):
            lines.append(f"   Evidence: {row['evidence']}")
        if row.get("fix"):
            lines.append(f"   Suggested fix: {row['fix']}")
    lines += ["", "Change only what the fix needs, and add or update a test that shows it."]
    return "\n".join(lines)


__all__ = [
    "VERDICTS",
    "hypothesis_detail",
    "hypothesis_fix_instructions",
    "investigator_instructions",
    "parse_hypothesis_verdict",
]
