"""Unit tests for the Harbor adapter plugin (``plugins/harbor_adapter``).

A fake Harbor environment runs commands on the host in a temporary
directory and rewrites the container paths ``/workspace`` and ``/solution``.
No Docker, Harbor install or model call is needed.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from agent_forge.config import ModelProfileSettings, load_config
from agent_forge.llm.base import TokenUsage
from plugins.harbor_adapter.run import (
    ORACLE_MODEL,
    RESULT_FILENAME,
    HarborRunSettings,
    estimate_profile_cost,
    run_in_environment,
)
from plugins.harbor_adapter.sandbox import HarborEnvironmentSandbox

_SMOKE_TASK = Path(__file__).resolve().parents[2] / "plugins/harbor_adapter/smoke_task"


@dataclass
class _Res:
    stdout: str
    stderr: str
    return_code: int


class FakeHarborEnvironment:
    """Host-backed stand-in for a Harbor environment whose workdir is ``/app``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.app = root / "app"
        self.solution = root / "solution"
        self.app.mkdir(parents=True)
        self.commands: list[str] = []

    def _map(self, text: str) -> str:
        targets = {"/workspace": self.app, "/solution": self.solution, "/app": self.app}
        return re.sub(r"/(?:workspace|solution|app)\b", lambda m: str(targets[m.group(0)]), text)

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> _Res:
        del env, user
        self.commands.append(command)
        if command == "pwd":
            return _Res("/app\n", "", 0)
        if "ln -s" in command:
            return _Res("", "", 0)
        proc = await asyncio.to_thread(
            subprocess.run,
            ["bash", "-c", self._map(command)],
            cwd=self._map(cwd) if cwd else str(self.app),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        return _Res(proc.stdout, proc.stderr, proc.returncode)

    async def upload_file(self, source_path: Path | str, target_path: str) -> None:
        dest = Path(self._map(target_path))
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Scripts address container paths, so rewrite them like commands.
        dest.write_text(self._map(Path(source_path).read_text()))

    async def download_file(self, source_path: str, target_path: Path | str) -> None:
        shutil.copyfile(self._map(source_path), target_path)


@pytest.fixture
def fake_env(tmp_path: Path) -> FakeHarborEnvironment:
    return FakeHarborEnvironment(tmp_path / "container")


@pytest.mark.asyncio
async def test_sandbox_maps_workspace_and_round_trips_files(
    fake_env: FakeHarborEnvironment,
) -> None:
    sandbox = HarborEnvironmentSandbox(fake_env)
    await sandbox.start(repo_path="ignored")
    assert sandbox.workdir == "/app"
    assert any("ln -s /app /workspace" in cmd for cmd in fake_env.commands)
    assert await sandbox.is_alive()

    await sandbox.write_file("/workspace/pkg/a.txt", "alpha\n")
    assert (fake_env.app / "pkg/a.txt").read_text() == "alpha\n"
    assert await sandbox.read_file("/workspace/pkg/a.txt") == "alpha\n"
    res = await sandbox.exec("cat pkg/a.txt && exit 3")
    assert (res.exit_code, res.stdout) == (3, "alpha\n")
    with pytest.raises(FileNotFoundError):
        await sandbox.read_file("/workspace/missing.txt")

    await sandbox.stop()
    assert not await sandbox.is_alive()
    with pytest.raises(RuntimeError):
        await sandbox.exec("true")


@pytest.mark.asyncio
async def test_oracle_run_solves_smoke_task_and_records_reproduction_metadata(
    fake_env: FakeHarborEnvironment, tmp_path: Path
) -> None:
    instruction = (_SMOKE_TASK / "instruction.md").read_text()
    settings = HarborRunSettings(model_name=ORACLE_MODEL, max_iterations=5, environment_type="fake")
    logs = tmp_path / "logs"
    result = await run_in_environment(
        instruction,
        fake_env,
        settings,
        logs_dir=logs,
        oracle_solution_dir=_SMOKE_TASK / "solution",
        cfg=load_config(),
    )

    # Outcome: the file the smoke verifier checks now has the expected content.
    assert (fake_env.app / "hello.txt").read_text() == "Hello from Agent Forge\n"
    assert result.run_state == "completed"
    assert result.error is None
    assert result.trajectory[0]["tool"] == "run_shell"
    assert result.trajectory[0]["success"] is True
    assert result.input_tokens > 0 and result.cost_usd == 0.0

    meta = result.metadata
    assert meta["harness"] == "agent-forge"
    assert meta["harness_commit"]
    assert meta["deterministic_oracle"] is True
    assert meta["model_id"] == "scripted-harbor-oracle"
    assert meta["sandbox"] == {
        "backend": "harbor",
        "environment_type": "fake",
        "workdir": "/app",
        "network_enabled": False,
        "command_timeout_seconds": 600,
        "isolate_git_history": False,
    }
    assert meta["budget"]["max_iterations"] == 5
    assert set(meta["reasoning"]) == {
        "reasoning_effort",
        "thinking_mode",
        "thinking_budget_tokens",
        "thinking_level",
    }
    saved = json.loads((logs / RESULT_FILENAME).read_text())
    assert saved["metadata"]["model_id"] == "scripted-harbor-oracle"


@pytest.mark.asyncio
async def test_oracle_without_solution_is_rejected(fake_env: FakeHarborEnvironment) -> None:
    with pytest.raises(ValueError, match="oracle_task_dir"):
        await run_in_environment(
            "anything", fake_env, HarborRunSettings(model_name=ORACLE_MODEL), cfg=load_config()
        )


@pytest.mark.asyncio
async def test_live_profile_without_credential_fails_before_running(
    fake_env: FakeHarborEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        await run_in_environment(
            "anything",
            fake_env,
            HarborRunSettings(model_name="gemini-4-hydrogen"),
            cfg=load_config(),
        )
    assert fake_env.commands == []


def test_profile_cost_uses_profile_rates() -> None:
    profile = ModelProfileSettings(
        provider="openai",
        model="custom-model",
        input_cost_per_million=2.0,
        output_cost_per_million=10.0,
    )
    usage = TokenUsage(prompt_tokens=1_000_000, completion_tokens=100_000, total_tokens=0)
    assert estimate_profile_cost(usage, profile) == pytest.approx(3.0)


def test_harbor_agent_class_when_harbor_is_installed(tmp_path: Path) -> None:
    pytest.importorskip("harbor")
    from plugins.harbor_adapter.agent import AgentForgeHarborAgent

    agent: Any = AgentForgeHarborAgent(
        logs_dir=tmp_path, model_name=ORACLE_MODEL, max_iterations="7"
    )
    assert AgentForgeHarborAgent.name() == "agent-forge"
    assert agent.version()
    assert agent._max_iterations == 7
