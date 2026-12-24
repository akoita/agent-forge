"""The status lines the terminal chat prints for tool calls."""

from __future__ import annotations

from typing import Any


def truncate_value(value: Any, *, max_len: int = 56) -> str:
    text = str(value).replace("\n", "\\n")
    return text[: max_len - 3] + "..." if len(text) > max_len else text


def format_tool_call_status(data: dict[str, Any]) -> str:
    tool_name = str(data.get("tool_name", "tool"))
    prefix = "[code-mode] " if data.get("code_mode") else ""
    args = data.get("arguments")
    if isinstance(args, dict) and args:
        first_k, first_v = next(iter(args.items()))
        return f"  -> {prefix}{tool_name}({first_k}={truncate_value(first_v)})"
    return f"  -> {prefix}{tool_name}()"


def format_tool_result_status(data: dict[str, Any]) -> str:
    tool_name = str(data.get("tool_name", "tool"))
    prefix = "[code-mode] " if data.get("code_mode") else ""
    exit_code = int(data.get("exit_code", 0) or 0)
    duration_ms = int(data.get("duration_ms", 0) or 0)
    has_err = bool(data.get("has_error")) or exit_code != 0
    if not has_err:
        return f"  [ok] {prefix}{tool_name} ({duration_ms}ms)"
    return f"  [err] {prefix}{tool_name} (exit {exit_code}, {duration_ms}ms)"
