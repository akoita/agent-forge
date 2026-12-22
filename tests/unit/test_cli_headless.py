"""Scripted (headless) CLI use: JSON event lines, prompt from a pipe or file (#628)."""

from __future__ import annotations

import inspect
import io
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import click
import pytest
from click.testing import CliRunner

from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.cli import main
from agent_forge.cli.headless import JsonlEventWriter, read_prompt_text
from agent_forge.orchestration.events import Event, EventBus, EventType

if TYPE_CHECKING:
    from pathlib import Path


def _runner() -> CliRunner:
    options = (
        {"mix_stderr": False} if "mix_stderr" in inspect.signature(CliRunner).parameters else {}
    )
    return CliRunner(**options)


class TestReadPromptText:
    def test_inline_value_is_kept(self) -> None:
        assert read_prompt_text("Fix it", None, option="--task") == "Fix it"

    def test_dash_reads_stdin(self) -> None:
        text = read_prompt_text("-", None, option="--task", stdin=io.StringIO("line 1\nline 2\n"))
        assert text == "line 1\nline 2"

    def test_file_is_read(self, tmp_path: Path) -> None:
        path = tmp_path / "task.md"
        path.write_text("From a file\n", encoding="utf-8")
        assert read_prompt_text(None, path, option="--task") == "From a file"

    def test_both_sources_are_refused(self, tmp_path: Path) -> None:
        with pytest.raises(click.UsageError, match="not both"):
            read_prompt_text("x", tmp_path / "t", option="--task")

    def test_empty_required_text_is_refused(self) -> None:
        with pytest.raises(click.UsageError, match="--task is empty"):
            read_prompt_text("-", None, option="--task", stdin=io.StringIO("  \n"))

    def test_missing_file_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(click.UsageError, match="Cannot read"):
            read_prompt_text(None, tmp_path / "missing", option="--task")

    def test_optional_text_may_be_absent(self) -> None:
        assert read_prompt_text(None, None, option="--instructions", required=False) is None


async def test_writer_prints_stream_events_as_json_lines() -> None:
    out = io.StringIO()
    writer = JsonlEventWriter(out)
    bus = EventBus()
    await writer.attach(bus)

    await bus.publish(Event(EventType.RUN_STARTED, "r1", data={"task": "t", "model": "m"}))
    await bus.publish(Event(EventType.ASSISTANT_DELTA, "r1", data={"delta": "Hi"}))
    await bus.publish(Event(EventType.ITERATION_STARTED, "r1"))  # not part of the stream
    writer.write_result({"run_id": "r1", "state": "completed"})

    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [line["kind"] for line in lines] == ["run_started", "text_delta", "result"]
    assert lines[1] == {"kind": "text_delta", "run_id": "r1", "text": "Hi"}
    assert lines[-1]["state"] == "completed"


def _fake_run_agent(seen: dict[str, Any]) -> Any:
    async def fake(task: str, repo: str, *_args: object, **kwargs: Any) -> AgentRun:
        seen.update(task=task, **kwargs)
        print("runtime log")  # must not reach stdout in machine formats
        run = AgentRun(task=task, repo_path=repo, config=AgentConfig(), state=RunState.COMPLETED)
        writer = kwargs.get("event_writer")
        if writer is not None:
            bus = EventBus()
            await writer.attach(bus)
            await bus.publish(Event(EventType.RUN_STARTED, run.id, data={"task": task}))
            await bus.publish(
                Event(
                    EventType.TOOL_CALLED,
                    run.id,
                    data={"tool_name": "read_file", "tool_call_id": "c1", "arguments": {"p": 1}},
                )
            )
        return run

    return fake


def _invoke(args: list[str], seen: dict[str, Any], tmp_path: Path, **kwargs: Any) -> Any:
    with (
        patch("agent_forge.cli.runs._run_agent", side_effect=_fake_run_agent(seen)),
        patch("agent_forge.cli.run_support.USER_CONFIG_DIR", tmp_path),
    ):
        return _runner().invoke(
            main, ["run", "--repo", str(tmp_path), *args], env={"GEMINI_API_KEY": "k"}, **kwargs
        )


def test_run_stream_json_prints_events_then_result(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}
    result = _invoke(["--task", "Fix a bug", "--output-format", "stream-json"], seen, tmp_path)

    assert result.exit_code == 0, result.output
    lines = [json.loads(line) for line in result.stdout.splitlines()]
    assert [line["kind"] for line in lines] == ["run_started", "tool_started", "result"]
    assert lines[1]["tool"] == "read_file"
    assert lines[-1]["schema_version"] == "agent-forge-run-result-v1"
    assert lines[-1]["run_id"] == lines[0]["run_id"]


def test_run_json_keeps_one_result_object(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}
    result = _invoke(["--task", "Fix a bug", "--output-format", "json"], seen, tmp_path)

    assert result.exit_code == 0, result.output
    assert seen["event_writer"] is None
    assert "kind" not in json.loads(result.stdout)


def test_run_reads_task_from_stdin(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}
    result = _invoke(["--task", "-"], seen, tmp_path, input="A long\nmulti-line task\n")

    assert result.exit_code == 0, result.output
    assert seen["task"] == "A long\nmulti-line task"


def test_run_reads_task_and_instructions_from_files(tmp_path: Path) -> None:
    (tmp_path / "task.md").write_text("Task from file\n", encoding="utf-8")
    (tmp_path / "rules.md").write_text("Answer in French.\n", encoding="utf-8")
    seen: dict[str, Any] = {}
    result = _invoke(
        [
            "--task-file",
            str(tmp_path / "task.md"),
            "--instructions-file",
            str(tmp_path / "rules.md"),
        ],
        seen,
        tmp_path,
    )

    assert result.exit_code == 0, result.output
    assert seen["task"] == "Task from file"
    assert seen["instructions"] == "Answer in French."


def test_run_without_a_task_explains_the_options(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}
    result = _invoke([], seen, tmp_path)

    assert result.exit_code == 2
    assert "--task is empty" in result.stderr
    assert not seen


def test_run_refuses_two_stdin_readers(tmp_path: Path) -> None:
    result = _invoke(["--task", "-", "--instructions", "-"], {}, tmp_path, input="x")

    assert result.exit_code == 2
    assert "Only one of" in result.stderr


async def test_instructions_are_added_to_the_system_prompt(tmp_path: Path) -> None:
    from agent_forge.agent.runner import APP_INSTRUCTIONS_HEADER
    from agent_forge.cli import run_support
    from agent_forge.config import load_config

    captured: list[AgentRun] = []

    async def fake_execute(agent_run: AgentRun, *_args: object, **_kwargs: object) -> AgentRun:
        captured.append(agent_run)
        return agent_run

    with patch.object(run_support, "_execute_with_workspace", side_effect=fake_execute):
        await run_support._run_agent(
            "Fix a bug",
            str(tmp_path),
            load_config(),
            "gemini",
            "k",
            instructions="Answer in French.",
        )

    prompt = captured[0].config.system_prompt or ""
    assert prompt.endswith(APP_INSTRUCTIONS_HEADER + "Answer in French.")


def test_run_stream_json_ends_with_an_error_line_when_the_run_aborts(tmp_path: Path) -> None:
    async def aborting(*_args: object, **_kwargs: object) -> AgentRun:
        raise SystemExit(1)

    with patch("agent_forge.cli.runs._run_agent", side_effect=aborting):
        result = _runner().invoke(
            main,
            ["run", "--repo", str(tmp_path), "--task", "t", "--output-format", "stream-json"],
            env={"GEMINI_API_KEY": "k"},
        )

    assert result.exit_code == 1
    assert json.loads(result.stdout.splitlines()[-1])["kind"] == "error"


@pytest.mark.parametrize("output_format", ["text", "json", "stream-json"])
def test_run_without_a_sandbox_prints_the_reason_and_no_traceback(
    tmp_path: Path, output_format: str
) -> None:
    from agent_forge.llm.errors import SandboxStartupError

    reason = "No sandbox can run on this machine. Install it: sudo apt install bubblewrap"

    async def _no_sandbox(*_args: Any, **_kwargs: Any) -> None:
        raise SandboxStartupError(reason)

    with (
        patch("agent_forge.cli.runs._run_agent", side_effect=_no_sandbox),
        patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}),
    ):
        result = _runner().invoke(
            main,
            ["run", "--task", "x", "--repo", str(tmp_path), "--output-format", output_format],
        )

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Install it: sudo apt install bubblewrap" in " ".join(result.stderr.split())
    assert "agent-forge doctor" in result.stderr
    if output_format == "text":
        assert result.stdout == ""
    else:
        assert json.loads(result.stdout) == {"kind": "error", "message": reason}
