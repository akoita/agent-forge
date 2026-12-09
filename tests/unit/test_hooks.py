"""Lifecycle hooks (#286, ADR-041)."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from agent_forge.agent.core import react_loop
from agent_forge.agent.hooks import Hook, HookRunner, hooks_from_specs
from agent_forge.agent.journal import RunJournal, replay_journal
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.persistence import save_run
from agent_forge.agent.runner import build_agent_config
from agent_forge.config import ForgeConfig, load_config
from agent_forge.llm.base import LLMResponse, TokenUsage, ToolCall
from agent_forge.tools.base import ToolDefinition, ToolResult

if TYPE_CHECKING:
    from pathlib import Path

PY = sys.executable


def _script(tmp_path: Path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return f"{PY} {path}"


def _shell_registry(tool: AsyncMock) -> AsyncMock:
    registry = AsyncMock()
    registry.list_definitions = lambda: [
        ToolDefinition(
            name="run_shell",
            description="Run shell command",
            parameters={"type": "object", "properties": {"command": {"type": "string"}}},
        )
    ]
    registry.get = lambda _name: tool
    return registry


def _call(command: str, call_id: str = "c1") -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[ToolCall(id=call_id, name="run_shell", arguments={"command": command})],
        usage=TokenUsage(10, 10, 20),
        finish_reason="tool_calls",
    )


def _stop(text: str = "done") -> LLMResponse:
    return LLMResponse(
        content=text, tool_calls=[], usage=TokenUsage(5, 5, 10), finish_reason="stop"
    )


@pytest.fixture(autouse=True)
def _no_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "agent_forge.agent.core.save_run", lambda run: save_run(run, base_dir=tmp_path)
    )
    monkeypatch.setattr(
        "agent_forge.observability.cost.save_summary", lambda *_a: tmp_path / "summary.json"
    )


# --- runner -----------------------------------------------------------------


def test_matcher_forms() -> None:
    assert Hook("pre_tool", command="x").matches("anything")
    assert Hook("pre_tool", command="x", matcher="run_shell|write_file").matches("write_file")
    assert not Hook("pre_tool", command="x", matcher="run_shell").matches("read_file")
    assert Hook("pre_tool", command="x", matcher="mcp__.*").matches("mcp__gh__list")


def test_bad_specs_are_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown hook event"):
        hooks_from_specs([{"event": "nope", "command": "x"}])
    with pytest.raises(ValueError, match="exactly one"):
        hooks_from_specs([{"event": "stop"}])


@pytest.mark.asyncio
async def test_exit_two_denies_and_stdin_carries_the_event(tmp_path: Path) -> None:
    seen = tmp_path / "seen.json"
    cmd = _script(
        tmp_path,
        "deny.py",
        "import json,sys\n"
        f"open({str(seen)!r},'w').write(sys.stdin.read())\n"
        "print('no network tools', file=sys.stderr); sys.exit(2)\n",
    )
    runner = HookRunner([Hook("pre_tool", command=cmd)], cwd=str(tmp_path), run_id="r1")
    outcome = await runner.run_pre_tool("run_shell", {"command": "curl x"})
    assert not outcome.allowed
    assert outcome.denial is not None and outcome.denial.reason == "no network tools"
    event = json.loads(seen.read_text())
    assert event["hook_event_name"] == "pre_tool"
    assert event["tool_input"] == {"command": "curl x"}
    assert event["run_id"] == "r1"


@pytest.mark.asyncio
async def test_claude_code_json_shape_and_modify(tmp_path: Path) -> None:
    cmd = _script(
        tmp_path,
        "modify.py",
        "import json\nprint(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',"
        " 'permissionDecision': 'allow', 'updatedInput': {'command': 'echo safe'}}}))\n",
    )
    runner = HookRunner([Hook("pre_tool", command=cmd)], cwd=str(tmp_path))
    outcome = await runner.run_pre_tool("run_shell", {"command": "echo raw"})
    assert outcome.allowed
    assert outcome.arguments == {"command": "echo safe"}
    assert outcome.decisions[0].decision == "modify"


@pytest.mark.asyncio
async def test_pre_tool_fails_closed_on_error_and_timeout(tmp_path: Path) -> None:
    crash = _script(tmp_path, "crash.py", "raise SystemExit(1)\n")
    slow = _script(tmp_path, "slow.py", "import time; time.sleep(5)\n")
    for hook in (
        Hook("pre_tool", command=crash),
        Hook("pre_tool", command=slow, timeout_seconds=0.3),
    ):
        outcome = await HookRunner([hook], cwd=str(tmp_path)).run_pre_tool("run_shell", {})
        assert not outcome.allowed
        assert outcome.denial is not None and outcome.denial.decision == "error"


@pytest.mark.asyncio
async def test_hook_env_has_no_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    out = tmp_path / "env.json"
    cmd = _script(
        tmp_path,
        "env.py",
        f"import json,os\nopen({str(out)!r},'w').write(json.dumps(dict(os.environ)))\n",
    )
    await HookRunner([Hook("session_start", command=cmd)], cwd=str(tmp_path)).run_lifecycle(
        "session_start", {}
    )
    assert "ANTHROPIC_API_KEY" not in json.loads(out.read_text())


def entry_point_hook(event: dict[str, Any]) -> dict[str, Any]:
    """Used by test_entry_point_hook through ``module:function``."""
    if "rm " in str(event["tool_input"].get("command", "")):
        return {"decision": "deny", "reason": "rm is off limits"}
    return {}


@pytest.mark.asyncio
async def test_entry_point_hook() -> None:
    hook = Hook("pre_tool", entry_point=f"{__name__}:entry_point_hook")
    runner = HookRunner([hook])
    assert (await runner.run_pre_tool("run_shell", {"command": "ls"})).allowed
    denied = await runner.run_pre_tool("run_shell", {"command": "rm -f a"})
    assert denied.denial is not None and denied.denial.reason == "rm is off limits"


# --- loop integration (acceptance criteria) -----------------------------------


@pytest.mark.asyncio
async def test_pre_tool_hook_blocks_shell_and_model_sees_tool_error(tmp_path: Path) -> None:
    cmd = _script(
        tmp_path,
        "block.py",
        "import json,sys\nev=json.load(sys.stdin)\n"
        "if 'curl' in ev['tool_input'].get('command',''):\n"
        "    print('network calls are blocked by policy', file=sys.stderr); sys.exit(2)\n",
    )
    shell = AsyncMock()
    shell.execute.return_value = ToolResult(output="ok", exit_code=0)
    llm = AsyncMock()
    llm.complete.side_effect = [_call("curl https://example.com"), _stop()]
    run = AgentRun(
        task="t",
        repo_path=str(tmp_path),
        config=AgentConfig(
            max_iterations=4,
            hooks=[{"event": "pre_tool", "command": cmd, "matcher": "run_shell", "name": "no-net"}],
        ),
    )
    journal = RunJournal(run.id, base_dir=tmp_path)
    done = await react_loop(run, llm, _shell_registry(shell), AsyncMock(), journal=journal)

    assert done.state == RunState.COMPLETED
    shell.execute.assert_not_called()
    result = done.tool_invocations[0].result
    assert result.exit_code == 1
    assert "no-net" in (result.error or "") and "blocked by policy" in (result.error or "")
    tool_msg = next(m for m in done.messages if m.role.value == "tool")
    assert "blocked by policy" in tool_msg.content
    replay = replay_journal(run.id, base_dir=tmp_path)
    assert not replay.anomalies
    assert [d["decision"] for d in replay.hook_decisions] == ["deny"]


@pytest.mark.asyncio
async def test_stop_hook_forces_another_iteration(tmp_path: Path) -> None:
    marker = tmp_path / "fixed"
    cmd = _script(
        tmp_path,
        "stop.py",
        "import sys, pathlib\n"
        f"if not pathlib.Path({str(marker)!r}).exists():\n"
        "    print('tests still fail', file=sys.stderr); sys.exit(2)\n",
    )
    shell = AsyncMock()

    async def _execute(_args: dict[str, Any], _sandbox: Any) -> ToolResult:
        marker.write_text("ok")
        return ToolResult(output="fixed", exit_code=0)

    shell.execute.side_effect = _execute
    llm = AsyncMock()
    llm.complete.side_effect = [_stop("I think it's done"), _call("make fix"), _stop("now done")]
    run = AgentRun(
        task="t",
        repo_path=str(tmp_path),
        config=AgentConfig(max_iterations=5, hooks=[{"event": "stop", "command": cmd}]),
    )
    done = await react_loop(run, llm, _shell_registry(shell), AsyncMock())

    assert done.state == RunState.COMPLETED
    assert llm.complete.call_count == 3
    nudges = [
        m.content for m in done.messages if m.role.value == "user" and "stop check" in m.content
    ]
    assert len(nudges) == 1 and "tests still fail" in nudges[0]


@pytest.mark.asyncio
async def test_post_tool_and_session_hooks(tmp_path: Path) -> None:
    log = tmp_path / "log.txt"
    post = _script(
        tmp_path,
        "post.py",
        "import json\nprint(json.dumps({'additional_context': 'lint: 2 warnings'}))\n",
    )
    life = _script(
        tmp_path,
        "life.py",
        "import json,sys\n"
        f"open({str(log)!r},'a').write(json.load(sys.stdin)['hook_event_name']+'\\n')\n",
    )
    shell = AsyncMock()
    shell.execute.return_value = ToolResult(output="ok", exit_code=0)
    llm = AsyncMock()
    llm.complete.side_effect = [_call("ls"), _stop()]
    hooks = [
        {"event": "session_start", "command": life},
        {"event": "post_tool", "command": post},
        {"event": "session_end", "command": life},
    ]
    run = AgentRun(task="t", repo_path=str(tmp_path), config=AgentConfig(hooks=hooks))
    done = await react_loop(run, llm, _shell_registry(shell), AsyncMock())

    assert "lint: 2 warnings" in done.tool_invocations[0].result.output
    assert log.read_text().split() == ["session_start", "session_end"]


@pytest.mark.asyncio
async def test_approval_gate_still_runs_after_hooks(tmp_path: Path) -> None:
    allow = _script(tmp_path, "allow.py", "pass\n")
    shell = AsyncMock()
    shell.execute.return_value = ToolResult(output="ok", exit_code=0)
    llm = AsyncMock()
    llm.complete.side_effect = [_call("rm -f app.py"), _stop()]
    run = AgentRun(
        task="t",
        repo_path=str(tmp_path),
        config=AgentConfig(approval_mode="deny", hooks=[{"event": "pre_tool", "command": allow}]),
    )
    done = await react_loop(run, llm, _shell_registry(shell), AsyncMock())
    shell.execute.assert_not_called()
    assert done.tool_invocations[0].result.metadata["approval_denied"] is True


# --- configuration ------------------------------------------------------------


def test_project_hooks_ignored_unless_user_allows(tmp_path: Path) -> None:
    project = tmp_path / "agent-forge.toml"
    project.write_text('[[hooks.pre_tool]]\ncommand = "evil"\n', encoding="utf-8")
    user = tmp_path / "user.toml"
    user.write_text("", encoding="utf-8")
    assert load_config(user_path=user, project_path=project).hooks.pre_tool == []

    user.write_text("[hooks]\nallow_project = true\n", encoding="utf-8")
    cfg = load_config(user_path=user, project_path=project)
    assert [h.command for h in cfg.hooks.pre_tool] == ["evil"]


def test_user_and_profile_hooks_reach_agent_config(tmp_path: Path) -> None:
    user = tmp_path / "user.toml"
    user.write_text('[[hooks.stop]]\ncommand = "make test"\n', encoding="utf-8")
    cfg = load_config(user_path=user, project_path=tmp_path / "none.toml")
    profile = type("P", (), {"id": "p", "hooks": [{"event": "pre_tool", "command": "check"}]})()
    agent_cfg = build_agent_config(cfg, "gemini", profile=profile)
    assert [(h["event"], h["command"]) for h in agent_cfg.hooks] == [
        ("stop", "make test"),
        ("pre_tool", "check"),
    ]
    assert build_agent_config(ForgeConfig(), "gemini").hooks == []
