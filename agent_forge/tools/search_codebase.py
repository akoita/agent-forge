"""search_codebase tool — ripgrep with POSIX grep and host-side fallbacks."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.tools.base import Tool, ToolResult
from agent_forge.workspace_root import sandbox_root

if TYPE_CHECKING:
    from agent_forge.sandbox.base import ExecResult, Sandbox

SEARCH_TIMEOUT_SECONDS = 30
"""How long one search may run before it is stopped and reported as a tool error."""

SKIPPED_DIR_NAMES: tuple[str, ...] = (
    ".git",
    "node_modules",
    ".pnpm-store",
    ".venv",
    "__pycache__",
)
"""Directory names never searched, at any depth: VCS data, dependencies, caches."""

SKIPPED_DIR_PATHS: tuple[str, ...] = (".claude/worktrees",)
"""Folder paths never searched, at any depth: agent worktrees that copy the repository."""

MAX_FILE_SIZE = "2M"
"""Files larger than this (bundles, lockfiles, data dumps) are not searched."""

_MAX_LINE_CHARS = 500


def _rg_exclude_args() -> list[str]:
    globs = [f"!**/{name}/" for name in SKIPPED_DIR_NAMES]
    globs += [f"!**/{path}/" for path in SKIPPED_DIR_PATHS]
    args: list[str] = []
    for glob in globs:
        args += ["--glob", shlex.quote(glob)]
    return args


def _timeout_error(result: ExecResult) -> str:
    return (
        f"{result.stderr.strip() or 'The search timed out.'} The workspace is too large "
        "to search this way: narrow it with file_glob (for example 'packages/api/**/*.ts') "
        "or a more specific pattern."
    )


def _clip(line: str) -> str:
    line = line.rstrip()
    if len(line) <= _MAX_LINE_CHARS:
        return line
    return line[:_MAX_LINE_CHARS] + " …"


def _is_rg_missing(result: ExecResult) -> bool:
    if result.exit_code == 127:
        return True
    if result.exit_code == 0:
        return False
    lower = result.stderr.lower()
    return "rg" in lower and ("not found" in lower or "no such file" in lower)


def _matches_glob(rel_posix: str, filename: str, file_glob: str) -> bool:
    if not file_glob:
        return True
    return fnmatch.fnmatch(rel_posix, file_glob) or fnmatch.fnmatch(filename, file_glob)


def _search_host_workspace(
    host_root: Path,
    pattern: str,
    file_glob: str,
    max_results: int,
    workspace_root: str = "/workspace",
) -> tuple[int, list[dict[str, Any]], str]:
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return 2, [], f"Invalid regex pattern '{pattern}': {exc}"

    matches: list[dict[str, Any]] = []
    limit = max(1, int(max_results))
    for dirpath, dirnames, filenames in os.walk(host_root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in SKIPPED_DIR_NAMES
            and not any(
                (Path(dirpath) / d).as_posix().endswith(f"/{path}") for path in SKIPPED_DIR_PATHS
            )
        )
        for fname in sorted(filenames):
            file_path = Path(dirpath) / fname
            rel_posix = file_path.relative_to(host_root).as_posix()
            if not _matches_glob(rel_posix, fname, file_glob):
                continue
            try:
                raw = file_path.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw:
                continue
            text = raw.decode("utf-8", errors="replace")
            for line_no, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    matches.append(
                        {
                            "file": f"{workspace_root.rstrip('/')}/{rel_posix}",
                            "line": line_no,
                            "content": _clip(line),
                        }
                    )
                    if len(matches) >= limit:
                        return 0, matches, ""
    return 0, matches, ""


async def _search_with_grep(
    sandbox: Sandbox,
    pattern: str,
    file_glob: str,
    max_results: int,
) -> tuple[int, list[dict[str, Any]], str]:
    parts = ["grep", "-rnIE", *(f"--exclude-dir={name}" for name in SKIPPED_DIR_NAMES)]
    if file_glob:
        parts.append(f"--include={shlex.quote(file_glob)}")
    parts.extend([shlex.quote(pattern), shlex.quote(sandbox_root(sandbox))])
    result = await sandbox.exec(" ".join(parts), timeout_seconds=SEARCH_TIMEOUT_SECONDS)
    if result.exit_code == 1:
        return 0, [], ""
    if result.exit_code == 124:
        return 124, [], _timeout_error(result)
    if result.exit_code != 0:
        return (
            result.exit_code,
            [],
            result.stderr or f"grep failed with exit code {result.exit_code}",
        )

    matches: list[dict[str, Any]] = []
    limit = max(1, int(max_results))
    for raw_line in result.stdout.splitlines():
        split_parts = raw_line.split(":", 2)
        if len(split_parts) != 3 or not split_parts[1].isdigit():
            continue
        matches.append(
            {
                "file": split_parts[0],
                "line": int(split_parts[1]),
                "content": _clip(split_parts[2]),
            }
        )
        if len(matches) >= limit:
            break
    return 0, matches, ""


def _parse_rg_json_matches(stdout: str) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for line in stdout.strip().splitlines():
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if data.get("type") == "match":
            match_data = data.get("data", {})
            path_data = match_data.get("path", {})
            matches.append(
                {
                    "file": path_data.get("text", ""),
                    "line": match_data.get("line_number", 0),
                    "content": _clip(match_data.get("lines", {}).get("text", "")),
                }
            )
    return matches


class SearchCodebaseTool(Tool):
    """Search for a pattern across files in the workspace using ripgrep or fallbacks."""

    @property
    def name(self) -> str:
        return "search_codebase"

    @property
    def side_effecting(self) -> bool:
        return False

    @property
    def description(self) -> str:
        return (
            "Search the workspace for a regular expression with ripgrep and return matching "
            "lines with their file and line number, at most max_results (default 20). "
            "Narrow it with file_glob. It returns 'No matches found.' when nothing matches."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Search pattern (regex)",
                },
                "file_glob": {
                    "type": "string",
                    "description": "File glob filter (e.g. '*.py')",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of results (default: 20)",
                    "default": 20,
                },
            },
            "required": ["pattern"],
        }

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Search for a pattern using ``rg --json``, host search, or POSIX ``grep``."""
        pattern = arguments.get("pattern", "")
        file_glob = arguments.get("file_glob", "")
        try:
            max_results = max(1, int(arguments.get("max_results", 20)))
        except (TypeError, ValueError):
            return ToolResult(output="", error="max_results must be an integer", exit_code=1)

        if not pattern:
            return ToolResult(output="", error="Missing required argument: pattern", exit_code=1)

        start = time.monotonic()

        parts = [
            "rg",
            "--json",
            "--max-count",
            str(max_results),
            "--max-filesize",
            MAX_FILE_SIZE,
            *_rg_exclude_args(),
        ]
        if file_glob:
            parts += ["--glob", shlex.quote(file_glob)]
        parts += ["-e", shlex.quote(pattern), shlex.quote(sandbox_root(sandbox))]

        result = await sandbox.exec(" ".join(parts), timeout_seconds=SEARCH_TIMEOUT_SECONDS)

        if _is_rg_missing(result):
            host_ws = getattr(sandbox, "host_workspace_path", None)
            if isinstance(host_ws, str) and Path(host_ws).is_dir():
                code, matches, err = _search_host_workspace(
                    Path(host_ws), pattern, file_glob, max_results, sandbox_root(sandbox)
                )
            else:
                code, matches, err = await _search_with_grep(
                    sandbox, pattern, file_glob, max_results
                )
            elapsed_ms = int((time.monotonic() - start) * 1000)
            if code != 0:
                return ToolResult(
                    output="", error=err, exit_code=code, execution_time_ms=elapsed_ms
                )
            output = json.dumps(matches, indent=2) if matches else "No matches found."
            return ToolResult(output=output, exit_code=0, execution_time_ms=elapsed_ms)

        elapsed_ms = int((time.monotonic() - start) * 1000)
        if result.exit_code == 1:
            return ToolResult(
                output="No matches found.",
                exit_code=0,
                execution_time_ms=elapsed_ms,
            )

        if result.exit_code == 124:
            return ToolResult(
                output="",
                error=_timeout_error(result),
                exit_code=124,
                execution_time_ms=elapsed_ms,
            )

        if result.exit_code != 0:
            return ToolResult(
                output="",
                error=result.stderr or f"ripgrep failed with exit code {result.exit_code}",
                exit_code=result.exit_code,
                execution_time_ms=elapsed_ms,
            )

        matches = _parse_rg_json_matches(result.stdout)[:max_results]
        return ToolResult(
            output=json.dumps(matches, indent=2),
            exit_code=0,
            execution_time_ms=elapsed_ms,
        )
