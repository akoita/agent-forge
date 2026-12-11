"""Read-only workspace tools for the Super-Agent (#509).

The Super-Agent answers questions about the code itself instead of starting a
research thread. It gets three tools that only read the user's workspace:
``read_file``, ``list_directory`` and ``search_code``. They cannot write, run
commands or reach the network.

Every path goes through :class:`~agent_forge.acp.workspace.WorkspaceBridge`,
which keeps it inside the workspace root and refuses symlinks that leave it.
Files that usually hold secrets, and git's own directory, are refused too, so
their contents never reach the model provider.
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from agent_forge.acp.workspace import WorkspaceBridge
from agent_forge.host_git import safe_git_argv
from agent_forge.tools.base import Tool, ToolResult

if TYPE_CHECKING:
    from collections.abc import Iterator

    from agent_forge.sandbox.base import Sandbox

_SECRET_NAMES = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "credentials*.json",
    "*.keystore",
)
_SECRET_ALLOWED = (".env.example", ".env.sample", ".env.template")
_SKIP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".next",
        "target",
    }
)
_MAX_LINES = 400
_MAX_LINE_CHARS = 400
_MAX_LIST_ENTRIES = 300
_MAX_MATCHES = 60
_MAX_SEARCH_FILES = 5_000
_MAX_SEARCH_BYTES = 1_000_000
_GIT_TIMEOUT_SECONDS = 10


def is_secret_path(rel_path: str) -> bool:
    """Whether *rel_path* is a file that usually holds secrets, or lies in ``.git``."""
    parts = PurePosixPath(rel_path).parts
    if ".git" in parts:
        return True
    name = parts[-1] if parts else ""
    if name in _SECRET_ALLOWED:
        return False
    return any(fnmatch.fnmatch(name, pattern) for pattern in _SECRET_NAMES)


def _error(message: str) -> ToolResult:
    return ToolResult(output="", error=message, exit_code=1)


class _WorkspaceTool(Tool):
    """Base for a read-only tool on the host workspace; never touches the sandbox."""

    def __init__(self, root: str | Path) -> None:
        self._bridge = WorkspaceBridge(root)

    @property
    def side_effecting(self) -> bool:
        return False

    def _safe(self, rel_path: str, *, allow_root: bool = False) -> tuple[Path, str]:
        """Resolve *rel_path* in the workspace; raise ``ValueError`` when refused."""
        cleaned = rel_path.strip().removeprefix("./").strip("/")
        if cleaned and is_secret_path(cleaned):
            msg = f"{rel_path!r} may hold secrets, so it is not readable here."
            raise ValueError(msg)
        target = self._bridge.resolve_safe_path(cleaned, allow_root=allow_root or not cleaned)
        rel = target.relative_to(self._bridge.root).as_posix()
        if rel != "." and is_secret_path(rel):
            msg = f"{rel_path!r} may hold secrets, so it is not readable here."
            raise ValueError(msg)
        return target, rel


class WorkspaceReadFileTool(_WorkspaceTool):
    """Read lines of a text file in the user's workspace."""

    @property
    def name(self) -> str:
        return "read_file"

    @property
    def description(self) -> str:
        return (
            "Read a text file in the user's workspace, with line numbers. Use it to answer "
            "questions about the code without starting a thread. Read-only. Large files "
            f"come back {_MAX_LINES} lines at a time: pass start_line to read further."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Repo-relative file path."},
                "start_line": {"type": "integer", "minimum": 1, "description": "Default 1."},
            },
            "required": ["path"],
        }

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Return the file's lines from ``start_line``, numbered."""
        del sandbox
        try:
            target, rel = self._safe(str(arguments.get("path") or ""))
            if target.is_dir():
                return _error(f"{rel} is a directory; use list_directory.")
            content = self._bridge.read_file(rel)["content"]
        except (ValueError, OSError) as exc:
            return _error(str(exc))
        lines = content.splitlines()
        raw_start = arguments.get("start_line")
        start = raw_start if isinstance(raw_start, int) and raw_start > 0 else 1
        chunk = lines[start - 1 : start - 1 + _MAX_LINES]
        body = "\n".join(
            f"{start + i:>5}  {line[:_MAX_LINE_CHARS]}" for i, line in enumerate(chunk)
        )
        end = start + len(chunk) - 1
        more = (
            f"\n[{rel}: lines {start}-{end} of {len(lines)}; pass start_line={end + 1} for more]"
            if end < len(lines)
            else ""
        )
        return ToolResult(output=(body or f"[{rel} has no lines at {start}]") + more)


class WorkspaceListDirectoryTool(_WorkspaceTool):
    """List one directory of the user's workspace."""

    @property
    def name(self) -> str:
        return "list_directory"

    @property
    def description(self) -> str:
        return "List the files and folders in one directory of the user's workspace. Read-only."

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Repo-relative directory; default root."}
            },
        }

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Return the directory's entries, folders first, with a trailing ``/``."""
        del sandbox
        try:
            target, rel = self._safe(str(arguments.get("path") or ""), allow_root=True)
        except (ValueError, OSError) as exc:
            return _error(str(exc))
        if not target.is_dir():
            return _error(f"{rel} is not a directory.")
        names: list[str] = []
        for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name)):
            child_rel = child.name if rel == "." else f"{rel}/{child.name}"
            if child.name == ".git" or is_secret_path(child_rel):
                continue
            names.append(child.name + ("/" if child.is_dir() else ""))
        shown = names[:_MAX_LIST_ENTRIES]
        extra = len(names) - len(shown)
        tail = f"\n[and {extra} more]" if extra > 0 else ""
        return ToolResult(output=("\n".join(shown) or "(empty)") + tail)


class WorkspaceSearchCodeTool(_WorkspaceTool):
    """Search the user's workspace for a regular expression."""

    @property
    def name(self) -> str:
        return "search_code"

    @property
    def description(self) -> str:
        return (
            "Search the user's workspace for a regular expression and return matching "
            "lines as path:line: text. Skips git-ignored files when the folder is a git "
            "repository. Read-only."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Python regular expression."},
                "glob": {
                    "type": "string",
                    "description": "Optional file glob, for example '*.py' or 'src/**/*.ts'.",
                },
            },
            "required": ["pattern"],
        }

    def _candidates(self) -> Iterator[str]:
        """Repo-relative files to search: git's view when possible, else a walk."""
        root = self._bridge.root
        try:
            proc = subprocess.run(  # noqa: S603
                safe_git_argv(root, "ls-files", "-co", "--exclude-standard", "-z"),
                cwd=root,
                capture_output=True,
                timeout=_GIT_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            proc = None
        if proc is not None and proc.returncode == 0:
            yield from (p for p in proc.stdout.decode(errors="replace").split("\0") if p)
            return
        for path in root.rglob("*"):
            rel_parts = path.relative_to(root).parts
            if any(part in _SKIP_DIRS for part in rel_parts[:-1]):
                continue
            if path.is_file() and not path.is_symlink():
                yield path.relative_to(root).as_posix()

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Return up to ``_MAX_MATCHES`` matching lines."""
        del sandbox
        try:
            regex = re.compile(str(arguments.get("pattern") or ""))
        except re.error as exc:
            return _error(f"Invalid pattern: {exc}")
        if not regex.pattern:
            return _error("pattern must not be empty")
        glob = str(arguments.get("glob") or "").strip()
        matches: list[str] = []
        for scanned, rel in enumerate(self._candidates()):
            if scanned >= _MAX_SEARCH_FILES or len(matches) >= _MAX_MATCHES:
                break
            if is_secret_path(rel) or (glob and not _glob_match(rel, glob)):
                continue
            matches.extend(self._search_file(rel, regex, _MAX_MATCHES - len(matches)))
        if not matches:
            return ToolResult(output="No matches.")
        tail = f"\n[stopped at {_MAX_MATCHES} matches]" if len(matches) >= _MAX_MATCHES else ""
        return ToolResult(output="\n".join(matches) + tail)

    def _search_file(self, rel: str, regex: re.Pattern[str], limit: int) -> list[str]:
        try:
            target, rel = self._safe(rel)
            if not target.is_file() or target.stat().st_size > _MAX_SEARCH_BYTES:
                return []
            text = target.read_text(encoding="utf-8")
        except (ValueError, OSError, UnicodeDecodeError):
            return []
        found: list[str] = []
        for number, line in enumerate(text.splitlines(), start=1):
            if regex.search(line):
                found.append(f"{rel}:{number}: {line.strip()[:_MAX_LINE_CHARS]}")
                if len(found) >= limit:
                    break
        return found


def _glob_match(rel: str, glob: str) -> bool:
    """Match *glob* against the whole path, or the file name when it has no slash."""
    if "/" not in glob:
        return fnmatch.fnmatch(PurePosixPath(rel).name, glob)
    return PurePosixPath(rel).match(glob) or fnmatch.fnmatch(rel, glob)


def workspace_read_tools(root: str | Path) -> list[Tool]:
    """The Super-Agent's read-only workspace tools for *root*."""
    return [
        WorkspaceReadFileTool(root),
        WorkspaceListDirectoryTool(root),
        WorkspaceSearchCodeTool(root),
    ]
