"""Review swarms: read-only reviewers report claims, refuters try to disprove each one.

A ``review`` swarm (RFC-007, issue #397) looks at a change with one or more
read-only reviewers, each through one lens (for example correctness, tests,
or security). Every reviewer ends its reply with its claims as JSON. Each claim
then goes to one read-only refuter, whose job is to show the claim is wrong.
Only claims that hold are reported. The report can become one fix thread.

This module holds the prompts, the parsing and the report; the swarm runtime
starts the members and calls it.
"""

from __future__ import annotations

import json
import re
from typing import Any

CLAIM_FIELDS = ("title", "file", "line", "detail")
_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
_LAST_OBJECT = re.compile(r"(\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\})\s*$", re.DOTALL)
_MAX_TEXT = 600

DEFAULT_LENSES = ("correctness",)
"""One independent critic by default; more lenses are opt-in."""

_LENS_HINTS = {
    "correctness": "logic errors, wrong results, unhandled cases, and broken contracts",
    "tests": "missing or weak tests, and tests that do not check what they claim",
    "security": "injection, unsafe input handling, leaked secrets, and missing access checks",
    "performance": "needless work, repeated I/O, and costs that grow with input size",
}

REVIEWER_TAIL = """\

You are a read-only reviewer: you cannot change files. Look only through this \
lens: {lens} ({hint}). Report a problem only when you can point to the code that \
shows it. End your reply with one JSON block and nothing after it:
```json
{{"claims": [
  {{"title": "short name", "file": "path", "line": 12, "detail": "what is wrong and why"}}
]}}
```
Use {{"claims": []}} when you see nothing wrong."""

REFUTER_TEMPLATE = """\
A reviewer made the claim below about this goal: {goal}

Claim: {title}
Where: {where}
Detail: {detail}

You are a read-only checker: you cannot change files. Try to show that the \
claim is wrong: read the code it points to and anything that guards against \
it. Decide "refuted" only if the code clearly shows the claim is wrong; \
otherwise "holds". End your reply with one JSON block and nothing after it:
```json
{{"verdict": "holds", "reason": "one or two sentences"}}
```"""


def _clip(value: Any, limit: int = _MAX_TEXT) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def reviewer_instructions(goal: str, lens: str, extra: str = "") -> str:
    """Instructions for one reviewer member: the goal, then the lens and output format."""
    lens = lens.strip() or "correctness"
    hint = _LENS_HINTS.get(lens.lower(), "problems a careful reviewer would raise")
    body = goal.strip()
    if extra.strip():
        body += "\n\n" + extra.strip()
    return body + REVIEWER_TAIL.format(lens=lens, hint=hint)


def _json_block(text: str) -> Any:
    """The last JSON object in *text*: a fenced block first, else a trailing object."""
    blocks = _FENCED_JSON.findall(text or "")
    candidates = list(reversed(blocks))
    tail = _LAST_OBJECT.search((text or "").strip())
    if tail:
        candidates.append(tail.group(1))
    for raw in candidates:
        try:
            return json.loads(raw)
        except ValueError:
            continue
    return None


def parse_claims(text: str, *, lens: str = "", reviewer: str = "") -> list[dict[str, Any]] | None:
    """Read a reviewer's claims from the JSON block at the end of its reply.

    Returns:
        The claims, each with ``title``, ``file``, ``line``, ``detail``,
        ``lens`` and ``reviewer``; an empty list when the reviewer saw nothing;
        ``None`` when the reply has no readable claims block.
    """
    data = _json_block(text)
    if not isinstance(data, dict) or not isinstance(data.get("claims"), list):
        return None
    out: list[dict[str, Any]] = []
    for raw in data["claims"]:
        if not isinstance(raw, dict) or not _clip(raw.get("title"), 160):
            continue
        line = raw.get("line")
        out.append(
            {
                "title": _clip(raw.get("title"), 160),
                "file": _clip(raw.get("file"), 300),
                "line": int(line) if isinstance(line, int | float) and line > 0 else None,
                "detail": _clip(raw.get("detail")),
                "lens": lens,
                "reviewer": reviewer,
            }
        )
    return out


def dedupe_claims(claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge claims about the same file and line, or with the same title and file."""
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    for claim in claims:
        where = f"{claim['file']}:{claim['line']}" if claim.get("line") else ""
        keys = [("title", f"{claim['file']}|{claim['title'].lower()}")]
        if where:
            keys.append(("where", where))
        found = next((seen[k] for k in keys if k in seen), None)
        if found is not None:
            lenses = {*found.get("lenses", [found["lens"]]), claim["lens"]}
            found["lenses"] = sorted(lens for lens in lenses if lens)
            continue
        claim = {**claim, "lenses": [claim["lens"]] if claim.get("lens") else []}
        for k in keys:
            seen[k] = claim
        out.append(claim)
    return out


def refuter_instructions(goal: str, claim: dict[str, Any]) -> str:
    """Instructions for the refuter of one claim."""
    where = claim.get("file") or "not given"
    if claim.get("line"):
        where += f", line {claim['line']}"
    return REFUTER_TEMPLATE.format(
        goal=goal.strip(), title=claim["title"], where=where, detail=claim.get("detail") or "-"
    )


def parse_verdict(text: str) -> tuple[str, str]:
    """Read a refuter's verdict: ``holds``, ``refuted``, or ``unclear`` with a reason."""
    data = _json_block(text)
    if isinstance(data, dict):
        verdict = str(data.get("verdict") or "").strip().lower()
        if verdict in ("holds", "refuted"):
            return verdict, _clip(data.get("reason"))
    return "unclear", "The checker gave no readable verdict, so the claim is kept."


def fix_instructions(goal: str, claims: list[dict[str, Any]]) -> str:
    """Instructions for one thread that fixes every claim that held."""
    lines = [f"Fix the problems a review found. The review was about: {goal.strip()}", ""]
    for i, claim in enumerate(claims, start=1):
        where = claim.get("file") or ""
        if claim.get("line"):
            where += f":{claim['line']}"
        lines.append(f"{i}. {claim['title']}" + (f" ({where})" if where else ""))
        if claim.get("detail"):
            lines.append(f"   {claim['detail']}")
        if claim.get("reason"):
            lines.append(f"   Checked: {claim['reason']}")
    lines += ["", "Change only what these problems need, and add or update tests for them."]
    return "\n".join(lines)


__all__ = [
    "CLAIM_FIELDS",
    "DEFAULT_LENSES",
    "dedupe_claims",
    "fix_instructions",
    "parse_claims",
    "parse_verdict",
    "refuter_instructions",
    "reviewer_instructions",
]
