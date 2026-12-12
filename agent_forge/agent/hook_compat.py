"""Read cross-agent ``hooks.json`` files and speak their names (#625).

No single hooks standard exists. The format most agents read is Claude Code's
(https://code.claude.com/docs/en/hooks), which VS Code, Qwen Code and plugin
packages follow::

    {"hooks": {"PreToolUse": [{"matcher": "Bash",
        "hooks": [{"type": "command", "command": "./check.sh", "timeout": 30}]}]}}

This module maps that file onto Agent Forge hook specs. A hook loaded from such
a file is *standard-wired*: its matcher is tested against the standard tool
name (``Bash``) as well as ours (``run_shell``), and the event it receives uses
the standard event name, tool name and argument names.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

#: Standard event name, lower-cased with separators removed -> our event.
_EVENTS: dict[str, str] = {
    "sessionstart": "session_start",
    "pretooluse": "pre_tool",
    "posttooluse": "post_tool",
    "stop": "stop",
    "sessionend": "session_end",
}
#: Our event -> the name a standard-wired hook receives.
STANDARD_EVENT_NAMES: dict[str, str] = {
    "session_start": "SessionStart",
    "pre_tool": "PreToolUse",
    "post_tool": "PostToolUse",
    "stop": "Stop",
    "session_end": "SessionEnd",
}
#: Our tool -> the standard names a matcher may use for it. The first is sent.
TOOL_ALIASES: dict[str, tuple[str, ...]] = {
    "run_shell": ("Bash",),
    "shell_start": ("Bash",),
    "read_file": ("Read",),
    "write_file": ("Write",),
    "edit_file": ("Edit", "MultiEdit"),
    "apply_patch": ("Edit", "MultiEdit"),
    "search_codebase": ("Grep",),
    "list_directory": ("LS", "Glob"),
    "web_fetch": ("WebFetch",),
    "web_search": ("WebSearch",),
    "spawn_subagent": ("Task", "Agent"),
    "activate_skill": ("Skill",),
    "update_plan": ("TodoWrite",),
}
#: Our argument -> the standard argument, copied into a standard-wired event.
_ARG_ALIASES: dict[str, str] = {
    "path": "file_path",
    "old_text": "old_string",
    "new_text": "new_string",
}
_MAX_FILE_BYTES = 256 * 1024


def standard_tool_names(tool_name: str) -> tuple[str, ...]:
    """Standard names for our *tool_name*, or an empty tuple."""
    return TOOL_ALIASES.get(tool_name, ())


def to_standard_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Rewrite one of our hook events with standard names; ours stay alongside."""
    out = dict(payload)
    event = str(payload.get("hook_event_name", ""))
    out["hook_event_name"] = STANDARD_EVENT_NAMES.get(event, event)
    out["session_id"] = payload.get("run_id", "")
    tool = payload.get("tool_name")
    if isinstance(tool, str):
        aliases = standard_tool_names(tool)
        if aliases:
            out["tool_name"] = aliases[0]
            out["agent_forge_tool_name"] = tool
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        widened = dict(tool_input)
        for ours, theirs in _ARG_ALIASES.items():
            if ours in tool_input and theirs not in tool_input:
                widened[theirs] = tool_input[ours]
        out["tool_input"] = widened
    return out


def from_standard_input(updated: dict[str, Any], original: dict[str, Any]) -> dict[str, Any]:
    """Turn arguments a standard-wired hook rewrote back into ours."""
    out = dict(updated)
    for ours, theirs in _ARG_ALIASES.items():
        if theirs in out and theirs not in original:
            value = out.pop(theirs)
            if ours in original and out.get(ours, original[ours]) == original[ours]:
                out[ours] = value
    return out


def _event_key(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())


def _handlers(group: Any) -> tuple[str, list[Any]]:
    """Return a group's matcher and its handlers; a flat handler is its own group."""
    if not isinstance(group, dict):
        return "", []
    inner = group.get("hooks")
    if isinstance(inner, list):
        return str(group.get("matcher") or ""), inner
    return str(group.get("matcher") or ""), [group]


def _handler_spec(
    handler: Any, event: str, matcher: str, source: str, substitutions: dict[str, str]
) -> dict[str, Any] | None:
    """One command handler as a hook spec; ``None`` for any other handler type."""
    if not isinstance(handler, dict):
        return None
    command = handler.get("command") or handler.get("bash")
    if str(handler.get("type") or "command") != "command" or not isinstance(command, str):
        return None
    for needle, value in substitutions.items():
        command = command.replace(needle, value)
    if not command.strip():
        return None
    spec: dict[str, Any] = {
        "event": event,
        "command": command.strip(),
        "matcher": matcher,
        "wire": "standard",
        "source": source,
    }
    timeout = handler.get("timeout", handler.get("timeoutSec"))
    if isinstance(timeout, int | float) and not isinstance(timeout, bool):
        spec["timeout_seconds"] = min(max(float(timeout), 1.0), 600.0)
    return spec


def parse_hooks_document(
    data: Any,
    *,
    source: str,
    env: dict[str, str] | None = None,
    substitutions: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Turn a parsed ``hooks.json`` into hook specs.

    Args:
        data: The parsed JSON document.
        source: Where it came from, shown in listings and the journal.
        env: Extra environment variables for each command.
        substitutions: Literal ``${NAME}`` texts replaced in commands, one pass.

    Returns:
        The specs, and notes for what was skipped. Unsupported events and
        handler types are skipped, never guessed at.
    """
    notes: list[str] = []
    table = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        return [], [f"{source}: no 'hooks' object, ignored"]
    specs: list[dict[str, Any]] = []
    for raw_event, groups in table.items():
        event = _EVENTS.get(_event_key(str(raw_event)))
        if event is None:
            notes.append(f"{source}: event '{raw_event}' is not supported, skipped")
            continue
        for group in groups if isinstance(groups, list) else []:
            matcher, handlers = _handlers(group)
            for handler in handlers:
                spec = _handler_spec(handler, event, matcher, source, substitutions or {})
                if spec is None:
                    notes.append(f"{source}: a {raw_event} handler is not a command, skipped")
                    continue
                if env:
                    spec["env"] = dict(env)
                specs.append(spec)
    return specs, notes


def load_hooks_file(
    path: Path,
    *,
    source: str = "",
    env: dict[str, str] | None = None,
    substitutions: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Read one ``hooks.json`` file. A missing file gives nothing; a bad one a note."""
    label = source or str(path)
    if not path.is_file():
        return [], []
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            return [], [f"{label}: file is too large, ignored"]
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return [], [f"{label}: cannot read ({exc}), ignored"]
    return parse_hooks_document(data, source=label, env=env, substitutions=substitutions)


__all__ = [
    "STANDARD_EVENT_NAMES",
    "TOOL_ALIASES",
    "from_standard_input",
    "load_hooks_file",
    "parse_hooks_document",
    "standard_tool_names",
    "to_standard_payload",
]
