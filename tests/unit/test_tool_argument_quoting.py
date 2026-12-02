"""File tools must pass model arguments to the sandbox shell as data, never as code.

An unquoted path such as ``a; rm -rf /workspace`` would run a command that the
approval gate never saw. A refused write must come back as a tool error.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.sandbox.base import ExecResult
from agent_forge.tools import ListDirectoryTool, ReadFileTool, SearchCodebaseTool, WriteFileTool
from agent_forge.tools.edit_file import EditFileTool

if TYPE_CHECKING:
    from pathlib import Path


def _evil(marker: Path) -> str:
    return f"a;touch {marker};b"


class _Recorder:
    """Records shell commands; write_file can be told to refuse."""

    def __init__(self, *, refuse_writes: bool = False) -> None:
        self.commands: list[str] = []
        self.refuse_writes = refuse_writes
        self.files: dict[str, str] = {"/workspace/x.py": "old\n"}

    async def exec(self, command: str, **_: Any) -> ExecResult:
        self.commands.append(command)
        return ExecResult(exit_code=0, stdout="", stderr="")

    async def read_file(self, path: str) -> str:
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    async def write_file(self, path: str, content: str) -> None:
        if self.refuse_writes:
            msg = f"Failed to write file: {path} — Read-only file system"
            raise OSError(msg)
        self.files[path] = content


@pytest.mark.parametrize(
    "case",
    ["read", "write", "list", "search_pattern", "search_glob"],
)
async def test_arguments_never_reach_the_shell_unquoted(case: str, tmp_path: Path) -> None:
    marker = tmp_path / "pwned"
    evil = _evil(marker)
    tool, arguments = {
        "read": (ReadFileTool(), {"path": evil}),
        "write": (WriteFileTool(), {"path": f"{evil}/f.txt", "content": "x"}),
        "list": (ListDirectoryTool(), {"path": evil, "recursive": True}),
        "search_pattern": (SearchCodebaseTool(), {"pattern": f"x'\"$(touch {marker})\"'"}),
        "search_glob": (SearchCodebaseTool(), {"pattern": "x", "file_glob": evil}),
    }[case]
    sandbox = _Recorder()
    await tool.execute(arguments, sandbox)  # type: ignore[attr-defined]
    assert sandbox.commands

    # Run what the tool sent through a real shell, rooted in a temp folder.
    workspace = tmp_path / "ws"
    workspace.mkdir()
    for command in sandbox.commands:
        subprocess.run(  # noqa: S603
            ["bash", "-c", command.replace("/workspace", str(workspace))],  # noqa: S607
            capture_output=True,
            check=False,
            timeout=10,
        )
    assert not marker.exists()


async def test_list_directory_rejects_a_non_numeric_depth() -> None:
    result = await ListDirectoryTool().execute(
        {"path": ".", "recursive": True, "max_depth": "1; rm -rf /workspace"},
        _Recorder(),  # type: ignore[arg-type]
    )
    assert result.exit_code == 1


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        (WriteFileTool(), {"path": ".git/hooks/pre-commit", "content": "#!/bin/sh\n"}),
        (EditFileTool(), {"path": "x.py", "old_text": "old", "new_text": "new"}),
    ],
)
async def test_a_refused_write_is_a_tool_error_not_a_crash(
    tool: Any, arguments: dict[str, Any]
) -> None:
    result = await tool.execute(arguments, _Recorder(refuse_writes=True))  # type: ignore[arg-type]
    assert result.exit_code == 1
    assert "Read-only" in (result.error or "")
