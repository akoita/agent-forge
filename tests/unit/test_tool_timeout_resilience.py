"""A tool timeout is a tool error, never a failed run.

Covers the Studio crash where a search timed out just as its process exited:
``Process.kill()`` raised ``ProcessLookupError`` and the whole run failed.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent_forge.agent.tool_execution import _execute_with_retry
from agent_forge.sandbox.base import ExecResult
from agent_forge.sandbox.bwrap import BwrapSandbox, _kill_and_reap
from agent_forge.tools import search_codebase
from agent_forge.tools.base import ToolResult
from agent_forge.tools.search_codebase import (
    SearchCodebaseTool,
    _search_host_workspace,
)

if TYPE_CHECKING:
    from pathlib import Path


class TestKillAfterTimeout:
    @pytest.mark.asyncio
    async def test_kill_of_an_exited_process_does_not_raise(self) -> None:
        process = await asyncio.create_subprocess_exec(
            "true", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        await process.communicate()
        # On Python 3.11, communicate() can return a few loop steps before the
        # transport closes. Once it is closed, a bare kill() raises.
        for _ in range(10):
            await asyncio.sleep(0)
        with pytest.raises(ProcessLookupError):
            process.kill()

        await _kill_and_reap(process)

    @pytest.mark.asyncio
    async def test_bwrap_timeout_race_returns_timeout_result(self, tmp_path: Path) -> None:
        process = AsyncMock()
        process.kill = MagicMock(side_effect=ProcessLookupError)
        process.communicate = AsyncMock(side_effect=[TimeoutError, (b"", b"")])

        with (
            patch("agent_forge.sandbox.bwrap.platform.system", return_value="Linux"),
            patch("agent_forge.sandbox.bwrap.shutil.which", return_value="/usr/bin/bwrap"),
            patch(
                "agent_forge.sandbox.bwrap.asyncio.create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=process,
            ),
        ):
            sandbox = BwrapSandbox()
            await sandbox.start(str(tmp_path))
            result = await sandbox.exec("rg needle", timeout_seconds=1)

        assert result.exit_code == 124
        assert "timed out" in result.stderr


class TestCrashingToolIsAToolError:
    @pytest.mark.asyncio
    async def test_unexpected_exception_becomes_tool_error(self) -> None:
        tool = SimpleNamespace(
            name="search_codebase",
            streams_output=False,
            execute=AsyncMock(side_effect=ProcessLookupError()),
        )
        call = SimpleNamespace(id="c1", name="search_codebase", arguments={"pattern": "x"})
        sandbox = AsyncMock()
        sandbox.is_alive.return_value = True
        run = SimpleNamespace(id="run-1", repo_path="/repo")

        result = await _execute_with_retry(tool, call, sandbox, run, None)  # type: ignore[arg-type]

        assert isinstance(result, ToolResult)
        assert result.exit_code == 1
        assert "ProcessLookupError" in (result.error or "")

    @pytest.mark.asyncio
    async def test_cancellation_still_propagates(self) -> None:
        tool = SimpleNamespace(
            name="run_shell",
            streams_output=False,
            execute=AsyncMock(side_effect=asyncio.CancelledError()),
        )
        call = SimpleNamespace(id="c1", name="run_shell", arguments={})
        sandbox = AsyncMock()
        sandbox.is_alive.return_value = True
        run = SimpleNamespace(id="run-1", repo_path="/repo")

        with pytest.raises(asyncio.CancelledError):
            await _execute_with_retry(tool, call, sandbox, run, None)  # type: ignore[arg-type]


def _monorepo(root: Path) -> None:
    for rel in (
        "packages/api/src/handler.ts",
        "packages/api/node_modules/dep/index.js",
        "node_modules/.pnpm/dep/index.js",
        ".claude/worktrees/old-thread/packages/api/src/handler.ts",
        ".git/objects/blob",
    ):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("const needle = 1;\n")


class TestSearchSkipsCopiesAndDependencies:
    @pytest.mark.asyncio
    async def test_rg_command_excludes_heavy_folders(self) -> None:
        sandbox = AsyncMock()
        sandbox.exec.return_value = ExecResult(exit_code=1, stdout="", stderr="")

        await SearchCodebaseTool().execute({"pattern": "needle"}, sandbox)

        cmd = sandbox.exec.call_args.args[0]
        assert "'!**/node_modules/'" in cmd
        assert "'!**/.claude/worktrees/'" in cmd
        assert "--max-filesize" in cmd

    @pytest.mark.asyncio
    async def test_timeout_is_a_tool_error_with_a_hint(self) -> None:
        sandbox = AsyncMock()
        sandbox.exec.return_value = ExecResult(
            exit_code=124, stdout="", stderr="Command timed out after 30s"
        )

        result = await SearchCodebaseTool().execute({"pattern": "needle"}, sandbox)

        assert result.exit_code == 124
        assert "timed out" in (result.error or "")
        assert "file_glob" in (result.error or "")

    @pytest.mark.asyncio
    async def test_results_are_capped_at_max_results(self) -> None:
        lines = [
            json.dumps(
                {
                    "type": "match",
                    "data": {
                        "path": {"text": f"/workspace/f{i}.ts"},
                        "line_number": 1,
                        "lines": {"text": "needle\n"},
                    },
                }
            )
            for i in range(10)
        ]
        sandbox = AsyncMock()
        sandbox.exec.return_value = ExecResult(exit_code=0, stdout="\n".join(lines), stderr="")

        result = await SearchCodebaseTool().execute(
            {"pattern": "needle", "max_results": 3}, sandbox
        )

        assert len(json.loads(result.output)) == 3

    def test_host_fallback_skips_heavy_folders(self, tmp_path: Path) -> None:
        _monorepo(tmp_path)

        code, matches, _ = _search_host_workspace(tmp_path, "needle", "", 50)

        assert code == 0
        assert [m["file"] for m in matches] == ["/workspace/packages/api/src/handler.ts"]

    @pytest.mark.asyncio
    @pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep not installed")
    async def test_real_rg_skips_heavy_folders(self, tmp_path: Path) -> None:
        _monorepo(tmp_path)

        async def run(cmd: str, *, timeout_seconds: int) -> ExecResult:
            done = subprocess.run(  # noqa: S603 - test-built command
                ["bash", "-c", cmd.replace("/workspace", str(tmp_path))],  # noqa: S607
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout_seconds,
            )
            return ExecResult(done.returncode, done.stdout, done.stderr)

        sandbox = SimpleNamespace(exec=run, host_workspace_path=None)
        excludes = search_codebase._rg_exclude_args()
        # --hidden makes rg look inside .claude, as a repo-level rg config might.
        with patch.object(search_codebase, "_rg_exclude_args", lambda: ["--hidden", *excludes]):
            result = await SearchCodebaseTool().execute({"pattern": "needle"}, sandbox)  # type: ignore[arg-type]

        files = [m["file"] for m in json.loads(result.output)]
        assert files == [f"{tmp_path}/packages/api/src/handler.ts"]
