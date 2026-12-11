"""Tests for structured results with ``output_type`` (#571)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import pytest
from pydantic import BaseModel

from agent_forge import Agent
from agent_forge.agent.structured_output import SUBMIT_RESULT_TOOL, SubmitResultTool
from agent_forge.testing import FolderSandbox, ScriptedModel, call, init_repo, reply

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FORGE_SKILLS_ENABLED", "false")


class Ticket(BaseModel):
    title: str
    priority: Literal["low", "high"]
    labels: list[str] = []


@dataclass
class Point:
    x: int
    y: int


def _agent(model: ScriptedModel) -> Agent:
    return Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        max_iterations=8,
    )


def _repo(tmp_path: Path) -> Path:
    return init_repo(tmp_path / "repo", {"email.txt": "Login is broken for everyone!\n"})


def test_valid_submission_fills_output(tmp_path: Path) -> None:
    model = ScriptedModel(
        [
            call("read_file", path="email.txt"),
            call(SUBMIT_RESULT_TOOL, title="Login broken", priority="high"),
            reply("Filed."),
        ]
    )
    result = _agent(model).run_sync("Triage the email", repo=_repo(tmp_path), output_type=Ticket)

    assert result.state == "completed", result.error
    assert result.output == Ticket(title="Login broken", priority="high")
    assert SUBMIT_RESULT_TOOL in model.tools_offered[0]
    assert "call submit_result" in (model.requests[0][-1].content or "")


def test_invalid_submission_is_returned_to_the_model(tmp_path: Path) -> None:
    model = ScriptedModel(
        [
            call(SUBMIT_RESULT_TOOL, title="Login", priority="urgent"),
            call(SUBMIT_RESULT_TOOL, title="Login", priority="high", labels=["auth"]),
            reply("Filed."),
        ]
    )
    result = _agent(model).run_sync("Triage", repo=_repo(tmp_path), output_type=Ticket)

    assert result.state == "completed", result.error
    assert result.output.labels == ["auth"]
    first_result = [m for m in result.run.messages if m.role.value == "tool"][0]
    assert "priority" in (first_result.content or "")


def test_stopping_without_a_result_gets_reminders_then_fails(tmp_path: Path) -> None:
    model = ScriptedModel([reply("Done."), reply("Still done."), reply("Really done.")])
    result = _agent(model).run_sync("Triage", repo=_repo(tmp_path), output_type=Ticket)

    assert result.state == "verification_failed"
    assert result.output is None
    assert "without calling submit_result" in (result.error or "")
    reminders = [
        m for m in result.run.messages if m.role.value == "user" and "not finished" in m.content
    ]
    assert len(reminders) == 2


def test_reminder_recovers_the_run(tmp_path: Path) -> None:
    model = ScriptedModel([reply("Done."), call(SUBMIT_RESULT_TOOL, result=[1, 2]), reply("ok")])
    result = _agent(model).run_sync("Count", repo=_repo(tmp_path), output_type=list[int])
    assert result.state == "completed", result.error
    assert result.output == [1, 2]


def test_works_with_a_verify_command(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"calc.py": "def add(a, b):\n    return a - b\n"})
    model = ScriptedModel(
        [
            call("write_file", path="calc.py", content="def add(a, b):\n    return a + b\n"),
            call("run_shell", command="python3 -c 'from calc import add; print(add(1, 2))'"),
            call(SUBMIT_RESULT_TOOL, x=1, y=2),
            reply("Fixed."),
        ]
    )
    result = _agent(model).run_sync(
        "Fix add and report a point",
        repo=repo,
        verify_command="python3 -c 'from calc import add; assert add(2, 3) == 5'",
        output_type=Point,
    )
    assert result.state == "completed", result.error
    assert result.verified
    assert result.output == Point(1, 2)


def test_schemas_for_plain_and_model_types() -> None:
    model_tool = SubmitResultTool(Ticket)
    assert model_tool.parameters["required"] == ["title", "priority"]
    assert "$defs" not in str(model_tool.parameters)
    list_tool = SubmitResultTool(list[str])
    assert list_tool.parameters["required"] == ["result"]
    assert list_tool.parameters["properties"]["result"]["type"] == "array"
    with pytest.raises(TypeError, match="no JSON Schema"):
        SubmitResultTool(object())


async def test_dump_is_json_ready() -> None:
    tool = SubmitResultTool(Point)
    assert tool.dump() is None
    await tool.execute({"x": 1, "y": 2}, sandbox=None)  # type: ignore[arg-type]
    assert tool.dump() == {"x": 1, "y": 2}
