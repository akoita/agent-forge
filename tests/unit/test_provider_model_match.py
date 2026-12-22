"""A provider chosen without a model gets its own model; failed runs exit 1 (#767)."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.cli import main
from agent_forge.config import load_config

if TYPE_CHECKING:
    from pathlib import Path


def _model(tmp_path: Path, cli: dict[str, Any], project: str = "", user: str = "") -> str:
    project_path, user_path = tmp_path / "agent-forge.toml", tmp_path / "config.toml"
    project_path.write_text(project, encoding="utf-8")
    user_path.write_text(user, encoding="utf-8")
    with patch.dict("os.environ", {}, clear=True):
        config = load_config(cli, project_path=project_path, user_path=user_path)
    return config.agent.default_model


HAIKU = '[agent]\ndefault_provider = "anthropic"\ndefault_model = "claude-haiku-5-5"\n'


@pytest.mark.parametrize(
    ("cli", "project", "expected"),
    [
        ({"agent.default_provider": "openai"}, "", "gpt-6-luna"),
        ({"agent.default_provider": "openai"}, HAIKU, "gpt-6-luna"),
        ({"agent.default_provider": "anthropic"}, HAIKU, "claude-haiku-5-5"),
        (
            {"agent.default_provider": "openai", "agent.default_model": "gpt-6.2-sol"},
            HAIKU,
            "gpt-6.2-sol",
        ),
        ({"agent.default_provider": "gemini"}, "", "gemini-4-hydrogen"),
        ({}, HAIKU, "claude-haiku-5-5"),
    ],
)
def test_provider_without_a_model_gets_its_own(
    tmp_path: Path, cli: dict[str, Any], project: str, expected: str
) -> None:
    assert _model(tmp_path, cli, project) == expected


def test_project_provider_does_not_keep_the_user_model(tmp_path: Path) -> None:
    project = '[agent]\ndefault_provider = "openai"\n'
    assert _model(tmp_path, {}, project, HAIKU) == "gpt-6-luna"


@pytest.mark.parametrize(
    ("state", "code"), [(RunState.COMPLETED, 0), (RunState.FAILED, 1), (RunState.TIMEOUT, 1)]
)
def test_run_exit_code_follows_the_run_state(tmp_path: Path, state: RunState, code: int) -> None:
    async def _finished(*_args: Any, **_kwargs: Any) -> AgentRun:
        return AgentRun(task="t", repo_path=str(tmp_path), config=AgentConfig(), state=state)

    options = (
        {"mix_stderr": False} if "mix_stderr" in inspect.signature(CliRunner).parameters else {}
    )
    with patch("agent_forge.cli.runs._run_agent", side_effect=_finished):
        result = CliRunner(**options).invoke(
            main,
            ["run", "--repo", str(tmp_path), "--task", "t", "--output-format", "json"],
            env={"GEMINI_API_KEY": "k"},
        )
    assert result.exit_code == code
