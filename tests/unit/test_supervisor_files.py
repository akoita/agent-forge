"""The Super-Agent reads the user's files itself, read-only (#509)."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from agent_forge.super_agent.supervisor_files import (
    WorkspaceListDirectoryTool,
    WorkspaceReadFileTool,
    WorkspaceSearchCodeTool,
    is_secret_path,
)

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (root / "README.md").write_text("# Demo\n")
    (root / ".env").write_text("API_KEY=sk-secret\n")
    (root / ".env.example").write_text("API_KEY=\n")
    (root / "src" / "server.pem").write_text("-----BEGIN KEY-----\n")
    (tmp_path / "outside.txt").write_text("outside\n")
    return root


@pytest.mark.asyncio
async def test_read_file_returns_numbered_lines(workspace: Path) -> None:
    result = await WorkspaceReadFileTool(workspace).execute({"path": "src/calc.py"}, None)
    assert result.error is None
    assert "    1  def add(a, b):" in result.output
    assert "    2      return a + b" in result.output


@pytest.mark.asyncio
async def test_read_file_pages_large_files(workspace: Path) -> None:
    (workspace / "big.txt").write_text("".join(f"line {i}\n" for i in range(1, 1001)))
    tool = WorkspaceReadFileTool(workspace)
    first = await tool.execute({"path": "big.txt"}, None)
    assert "pass start_line=401 for more" in first.output
    later = await tool.execute({"path": "big.txt", "start_line": 990}, None)
    assert "  990  line 990" in later.output
    assert "for more" not in later.output


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", ["../outside.txt", "/etc/passwd", ".env", "src/server.pem", ".git/config"]
)
async def test_read_file_refuses_outside_and_secret_paths(workspace: Path, path: str) -> None:
    (workspace / ".git").mkdir(exist_ok=True)
    (workspace / ".git" / "config").write_text("[core]\n")
    result = await WorkspaceReadFileTool(workspace).execute({"path": path}, None)
    assert result.exit_code == 1
    assert "sk-secret" not in result.output


@pytest.mark.asyncio
async def test_read_file_refuses_a_symlink_that_leaves_the_workspace(workspace: Path) -> None:
    os.symlink(workspace.parent / "outside.txt", workspace / "link.txt")
    result = await WorkspaceReadFileTool(workspace).execute({"path": "link.txt"}, None)
    assert result.exit_code == 1
    assert "outside" not in result.output


@pytest.mark.asyncio
async def test_read_file_allows_example_env_files(workspace: Path) -> None:
    result = await WorkspaceReadFileTool(workspace).execute({"path": ".env.example"}, None)
    assert result.error is None


@pytest.mark.asyncio
async def test_list_directory_hides_secrets_and_git(workspace: Path) -> None:
    (workspace / ".git").mkdir()
    result = await WorkspaceListDirectoryTool(workspace).execute({}, None)
    assert result.output.splitlines() == ["src/", ".env.example", "README.md"]
    nested = await WorkspaceListDirectoryTool(workspace).execute({"path": "src"}, None)
    assert nested.output.splitlines() == ["calc.py"]


@pytest.mark.asyncio
async def test_search_code_finds_matches_and_skips_secrets(workspace: Path) -> None:
    tool = WorkspaceSearchCodeTool(workspace)
    hits = await tool.execute({"pattern": r"def add"}, None)
    assert hits.output == "src/calc.py:1: def add(a, b):"
    secret = await tool.execute({"pattern": "API_KEY=sk"}, None)
    assert secret.output == "No matches."
    by_glob = await tool.execute({"pattern": "Demo", "glob": "*.py"}, None)
    assert by_glob.output == "No matches."
    bad = await tool.execute({"pattern": "("}, None)
    assert bad.exit_code == 1


@pytest.mark.asyncio
async def test_search_code_respects_gitignore_in_a_repo(workspace: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)  # noqa: S607
    (workspace / ".gitignore").write_text("generated/\n")
    (workspace / "generated").mkdir()
    (workspace / "generated" / "out.py").write_text("def add(): pass\n")
    hits = await WorkspaceSearchCodeTool(workspace).execute({"pattern": "def add"}, None)
    assert hits.output == "src/calc.py:1: def add(a, b):"


def test_secret_path_rules() -> None:
    assert is_secret_path(".env.production")
    assert is_secret_path("deploy/id_ed25519")
    assert not is_secret_path(".env.example")
    assert not is_secret_path("src/environment.py")


def test_tools_never_change_anything(workspace: Path) -> None:
    for tool in (
        WorkspaceReadFileTool(workspace),
        WorkspaceListDirectoryTool(workspace),
        WorkspaceSearchCodeTool(workspace),
    ):
        assert tool.side_effecting is False
