"""End-of-turn receipt: what a run changed, ran, verified and cost, from its journal.

The receipt is derived only from the run journal, so it can be rebuilt for
any recorded run and its numbers always match the journal.
"""

from __future__ import annotations

import difflib
from datetime import datetime
from typing import TYPE_CHECKING, Any

from agent_forge.agent.check_integrity import CheckIntegrity
from agent_forge.agent.check_sandbox import clean_sandbox_record, sandbox_phrase
from agent_forge.agent.command_names import NamedLikeCommand
from agent_forge.agent.frozen_spec import SpecOutcome
from agent_forge.agent.new_protected_files import protected_files_summary, protected_lines
from agent_forge.agent.original_tests import OriginalTests
from agent_forge.llm.base import TokenUsage
from agent_forge.observability.cost import _estimate_cost
from agent_forge.tools.report_problem import problems_from_journal
from agent_forge.workspace_root import relative_to_root

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from agent_forge.agent.journal import JournalEntry

#: Tools whose ``command`` argument is a shell command the receipt lists.
_COMMAND_TOOLS = frozenset({"run_shell", "shell_start"})
_MAX_COMMAND_CHARS = 200


#: What the list of files leaves out. Each interface shows it next to the list.
COMMAND_FILES_NOTE = "Files changed by a command are not listed."


def _command_text(tool_name: str, arguments: dict[str, object]) -> str:
    """The command a call ran, or the text it typed into a running session."""
    if tool_name in _COMMAND_TOOLS:
        command = arguments.get("command")
        return command if isinstance(command, str) else ""
    typed_text = arguments.get("input")
    if tool_name != "shell_write" or not isinstance(typed_text, str) or not typed_text.strip():
        return ""
    return f"typed: {typed_text.strip()}"


def _relative(path: str, root: str | None) -> str:
    """Show a path relative to the sandbox mount or the workspace *root*."""
    if path.startswith("/"):
        rel = relative_to_root(path)
        if rel is not None and rel != ".":
            return rel
    if root:
        prefix = root.rstrip("/") + "/"
        if path.startswith(prefix):
            return path[len(prefix) :]
    return path


def _line_counts(old_text: str | None, new_text: str) -> tuple[int, int]:
    """Return (added, removed) lines between two versions of a file."""
    before = (old_text or "").splitlines()
    after = new_text.splitlines()
    added = removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after).get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return added, removed


def _unified_counts(preview: str) -> dict[str, tuple[int, int]]:
    """Return (added, removed) per path from a unified diff preview."""
    counts: dict[str, list[int]] = {}
    current: str | None = None
    for line in preview.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            # A deleted file's target is /dev/null: keep its source path.
            if target.startswith("b/"):
                current = target[2:]
            continue
        if line.startswith("--- "):
            source = line[4:].strip()
            current = source[2:] if source.startswith("a/") else None
            continue
        if current is None or line.startswith(("@@", "\\")):
            continue
        if line.startswith("+"):
            counts.setdefault(current, [0, 0])[0] += 1
        elif line.startswith("-"):
            counts.setdefault(current, [0, 0])[1] += 1
    return {path: (a, r) for path, (a, r) in counts.items()}


def _record_file(files: dict[str, dict[str, Any]], path: str, added: int, removed: int) -> None:
    entry = files.setdefault(path, {"path": path, "added": 0, "removed": 0, "edits": 0})
    entry["added"] += added
    entry["removed"] += removed
    entry["edits"] += 1


def _file_changes(
    result: Mapping[str, Any], files: dict[str, dict[str, Any]], root: str | None
) -> None:
    metadata = result.get("metadata")
    if not isinstance(metadata, dict):
        return
    diff = metadata.get("diff")
    if isinstance(diff, dict) and isinstance(diff.get("path"), str):
        old = diff.get("old_text")
        new = diff.get("new_text")
        added, removed = _line_counts(old if isinstance(old, str) else None, str(new or ""))
        _record_file(files, _relative(diff["path"], root), added, removed)
        return
    changed = metadata.get("changed_files")
    if isinstance(changed, list) and not metadata.get("dry_run"):
        counts = _unified_counts(str(metadata.get("diff_preview") or ""))
        for item in changed:
            if isinstance(item, dict) and item.get("status", "applied") == "applied":
                path = str(item.get("path", ""))
                if path:
                    _record_file(files, _relative(path, root), *counts.get(path, (0, 0)))


def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _verification(data: Mapping[str, Any]) -> dict[str, Any]:
    """The independent check, with what the change did to its own tests, if anything."""
    check: dict[str, Any] = {
        "command": data.get("command") or "",
        "passed": bool(data.get("passed")),
        "exit_code": data.get("exit_code"),
        "reason": data.get("reason") or "",
    }
    integrity = CheckIntegrity.from_record(data.get("integrity"))
    if integrity is not None and integrity.touched:
        check["protected_changes"] = integrity.touched
    originals = OriginalTests.from_record(data.get("original_tests"))
    if originals is not None:
        check["original_tests"] = originals.summary()
    spec = SpecOutcome.from_record(data.get("spec"))
    if spec is not None:
        check["spec"] = [f"{label}: {text}" for label, text in spec.summary()]
    alike = NamedLikeCommand.from_record(data.get("named_like_command"))
    if alike:
        check["named_like_command"] = alike.summary()
    if data.get("notes"):
        check["notes"] = [str(note) for note in data["notes"]]
    sandbox = clean_sandbox_record(data.get("sandbox"))
    if sandbox:
        check["sandbox"] = sandbox
    return check


def build_turn_receipt(
    entries: Iterable[JournalEntry],
    *,
    pricing_overrides: Mapping[str, Mapping[str, float]] | None = None,
    workspace_root: str | None = None,
) -> dict[str, Any]:
    """Summarize one run journal as an end-of-turn receipt.

    Args:
        entries: The run's journal entries, in order.
        pricing_overrides: Per-model USD/token overrides, as the cost tracker uses.
        workspace_root: Host path of the workspace, stripped from file paths.

    Returns:
        A JSON-ready dict with ``files``, ``commands``, ``verification``,
        ``tokens``, ``cost_usd``, ``duration_seconds``, ``tool_calls``, ``state``,
        ``problems`` (reports from the ``report_problem`` tool), ``model_fallback``
        (the model the run moved to after a refusal, or ``None``) and ``protected``
        (files that editors or git can run: see ``protected_files_summary``).
    """
    entries_list = list(entries)
    files: dict[str, dict[str, Any]] = {}
    commands: list[dict[str, Any]] = []
    verification: dict[str, Any] | None = None
    tokens = {"prompt": 0, "completion": 0, "total": 0}
    cost = 0.0
    tool_calls = 0
    state = ""
    first: datetime | None = None
    last: datetime | None = None

    for entry in entries_list:
        stamp = _parse_time(entry.timestamp)
        if stamp is not None:
            first = first or stamp
            last = stamp
        data = entry.data
        if entry.kind == "llm_response":
            usage = data.get("usage") or {}
            call = TokenUsage(
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                total_tokens=int(usage.get("total_tokens") or 0),
                cached_prompt_tokens=int(usage.get("cached_prompt_tokens") or 0),
                reported_cost_usd=usage.get("reported_cost_usd"),
            )
            tokens["prompt"] += call.prompt_tokens
            tokens["completion"] += call.completion_tokens
            tokens["total"] += call.total_tokens
            cost += _estimate_cost(
                call,
                str(data.get("model") or ""),
                pricing_overrides=pricing_overrides,
                reported_model=data.get("reported_model"),
            )
        elif entry.kind == "action_result":
            tool_calls += 1
            result = data.get("result") or {}
            exit_code = int(result.get("exit_code") or 0)
            arguments = data.get("arguments") or {}
            command = _command_text(str(data.get("tool_name")), arguments)
            if command:
                commands.append(
                    {
                        "command": command[:_MAX_COMMAND_CHARS],
                        "exit_code": exit_code,
                        "duration_ms": int(data.get("duration_ms") or 0),
                    }
                )
            if exit_code == 0 and not result.get("error"):
                _file_changes(result, files, workspace_root)
        elif entry.kind == "verification_recorded":
            verification = _verification(data)
        elif entry.kind == "state_transition":
            state = str(data.get("to_state") or state)

    duration = (last - first).total_seconds() if first and last else 0.0
    return {
        "files": sorted(files.values(), key=lambda item: item["path"]),
        "commands": commands,
        "verification": verification,
        "tokens": tokens,
        "cost_usd": round(cost, 6),
        "duration_seconds": round(duration, 3),
        "tool_calls": tool_calls,
        "state": state,
        "problems": problems_from_journal(entries_list),
        "model_fallback": _model_fallback(entries_list),
        "protected": protected_files_summary(entries_list),
    }


def run_receipt(
    run_id: str,
    *,
    pricing_overrides: Mapping[str, Mapping[str, float]] | None = None,
    workspace_root: str | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any] | None:
    """The receipt of a recorded run, or ``None`` when it left no journal.

    Args:
        run_id: The run.
        pricing_overrides: As for :func:`build_turn_receipt`.
        workspace_root: As for :func:`build_turn_receipt`.
        base_dir: The folder that holds the runs, when it is not the default one.
    """
    from agent_forge.agent.journal import RunJournal

    try:
        entries = RunJournal(run_id, base_dir=base_dir).load()
    except (OSError, ValueError):
        return None
    if not entries:
        return None
    return build_turn_receipt(
        entries, pricing_overrides=pricing_overrides, workspace_root=workspace_root
    )


def receipt_markdown(receipt: Mapping[str, Any]) -> str:
    """*receipt* as Markdown, ready for a pull request description."""
    lines = ["## Changes", ""]
    if receipt["files"]:
        lines += ["| File | Added | Removed |", "| --- | ---: | ---: |"]
        for item in receipt["files"]:
            lines.append(f"| {_code(item['path'])} | +{item['added']} | -{item['removed']} |")
    else:
        lines.append("No file was edited with the file tools.")
    if receipt["commands"]:
        lines += ["", COMMAND_FILES_NOTE]
        lines += ["", "## Commands run", ""]
        lines += [_command_line(item) for item in receipt["commands"]]
    protected = protected_lines(receipt.get("protected") or {}, code=_code)
    if protected:
        lines += ["", "## Files to check", "", *(f"- {line}" for line in protected)]
    lines += ["", "## Verification", ""]
    check = receipt["verification"]
    if check:
        reason = f" ({check['reason']})" if check["reason"] else ""
        verdict = "passed" if check["passed"] else "failed"
        where = sandbox_phrase(check.get("sandbox"))
        lines.append(f"- {_code(check['command'] or 'verify')}: {verdict}{reason}, {where}")
        if check.get("protected_changes"):
            changed = ", ".join(_code(path) for path in check["protected_changes"])
            lines.append(f"- Protected files changed: {changed}")
        if check.get("original_tests"):
            lines.append(f"- Original versions of the edited tests: {check['original_tests']}")
        lines += [f"- {line}" for line in check.get("spec") or []]
        if check.get("named_like_command"):
            lines.append(f"- {check['named_like_command']}.")
        lines += [f"- {note}" for note in check.get("notes") or []]
    else:
        lines.append("No independent check ran.")
    if receipt["problems"]:
        lines += ["", "## Problems reported", ""]
        lines += [f"- {item['kind']}: {item['detail']}" for item in receipt["problems"]]
    calls = receipt["tool_calls"]
    lines += [
        "",
        f"Agent Forge run: {calls} tool call{'' if calls == 1 else 's'}, "
        f"{receipt['tokens']['total']:,} tokens, ${receipt['cost_usd']:.4f}, "
        f"{receipt['duration_seconds']:.1f} s.",
    ]
    return "\n".join(lines)


def _command_line(item: Mapping[str, Any]) -> str:
    status = "passed" if item["exit_code"] == 0 else f"exit {item['exit_code']}"
    return f"- {_code(item['command'])}: {status}, {item['duration_ms'] / 1000:.1f} s"


def _code(text: str) -> str:
    # One line, and no backtick or bar that would end the code span or table cell.
    flat = " ".join(text.split()).replace("`", "'").replace("|", "\\|")
    return f"`{flat}`"


def _model_fallback(entries: list[JournalEntry]) -> dict[str, str] | None:
    """Return the refusal fallback the run took, as ``{"from", "to"}``, if any."""
    for entry in entries:
        if entry.kind == "model_fallback":
            return {"from": str(entry.data.get("from", "")), "to": str(entry.data.get("to", ""))}
    return None
