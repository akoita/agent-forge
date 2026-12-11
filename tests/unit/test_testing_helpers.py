"""Tests for the public test helpers in ``agent_forge.testing`` (#569)."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from typing import TYPE_CHECKING

import pytest

from agent_forge import Agent, LLMResponse, Message
from agent_forge.testing import (
    FolderSandbox,
    ScriptedModel,
    ScriptExhaustedError,
    call,
    calls,
    init_repo,
    reply,
)

if TYPE_CHECKING:
    from pathlib import Path

FIX = "def add(a, b):\n    return a + b\n"
CHECK = "python3 -c 'from calc import add; assert add(2, 3) == 5'"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FORGE_SKILLS_ENABLED", "false")


def _agent(model: ScriptedModel, **kwargs: object) -> Agent:
    return Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        max_iterations=6,
        **kwargs,  # type: ignore[arg-type]
    )


def test_scripted_model_drives_a_verified_run(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"calc.py": "def add(a, b):\n    return a - b\n"})
    model = ScriptedModel([call("write_file", path="calc.py", content=FIX), reply("Fixed add().")])

    result = _agent(model).run_sync("Fix add()", repo=repo, verify_command=CHECK)

    assert result.state == "completed", result.error
    assert result.verified
    assert "a + b" in result.patch
    assert result.message == "Fixed add()."
    assert model.tool_calls_made == ["write_file"]
    assert model.remaining == 0
    assert "write_file" in model.tools_offered[0]
    # The caller's repository is untouched: the agent worked on a scratch copy.
    assert "a - b" in (repo / "calc.py").read_text(encoding="utf-8")


def test_callable_steps_see_the_tool_output(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"notes.txt": "the answer is 42\n"})
    seen: list[str] = []

    def answer(messages: list[Message]) -> LLMResponse:
        seen.append(messages[-1].content or "")
        return LLMResponse(content="It says 42.", finish_reason="stop")

    model = ScriptedModel([call("read_file", path="notes.txt"), answer])
    result = _agent(model).run_sync("What is the answer?", repo=repo)

    assert result.state == "completed", result.error
    assert result.message == "It says 42."
    assert "42" in seen[0]


def test_parallel_calls_in_one_step(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"a.txt": "A", "b.txt": "B"})
    model = ScriptedModel(
        [calls(call("read_file", path="a.txt"), call("read_file", path="b.txt")), reply("done")]
    )
    result = _agent(model).run_sync("Read both", repo=repo)
    assert result.state == "completed", result.error
    assert model.tool_calls_made == ["read_file", "read_file"]


def test_running_out_of_steps_fails_with_a_clear_error(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"a.txt": "A"})
    model = ScriptedModel([call("read_file", path="a.txt")])
    result = _agent(model).run_sync("Read it", repo=repo)
    assert result.state == "failed"
    assert "ran out of steps" in (result.error or "")
    assert "has 1" in (result.error or "")


async def test_exhausted_script_raises() -> None:
    model = ScriptedModel([])
    with pytest.raises(ScriptExhaustedError, match="asked for step 1"):
        await model.complete([])


async def test_folder_sandbox_maps_workspace_and_refuses_escapes(tmp_path: Path) -> None:
    sandbox = FolderSandbox()
    await sandbox.start(str(tmp_path))
    await sandbox.write_file("/workspace/sub/x.txt", "hi")
    assert (tmp_path / "sub" / "x.txt").read_text(encoding="utf-8") == "hi"
    assert await sandbox.read_file("sub/x.txt") == "hi"
    result = await sandbox.exec("cat /workspace/sub/x.txt")
    assert result.stdout == "hi"
    with pytest.raises(ValueError, match="within the workspace"):
        await sandbox.read_file("../outside.txt")


def test_init_repo_commits_files(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "r", {"pkg/a.py": "x = 1\n", "data.bin": b"\x00\x01"})
    log = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "ls-files"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    )
    assert set(log.stdout.split()) == {"pkg/a.py", "data.bin"}


STANDALONE = textwrap.dedent(
    """
    import sys
    from agent_forge import Agent
    from agent_forge.testing import FolderSandbox, ScriptedModel, call, init_repo, reply

    repo = init_repo(sys.argv[1], {"calc.py": "def add(a, b):\\n    return a - b\\n"})
    model = ScriptedModel([
        call("write_file", path="calc.py", content="def add(a, b):\\n    return a + b\\n"),
        reply("Fixed add()."),
    ])
    agent = Agent(provider_factory=model.factory, sandbox_factory=FolderSandbox.factory,
                  api_key="unused")
    check = "python3 -c 'from calc import add; assert add(2, 3) == 5'"
    result = agent.run_sync("Fix add()", repo=repo, verify_command=check)
    print(result.state, result.verified)
    """
)


def test_standalone_app_test_needs_no_key(tmp_path: Path) -> None:
    """Acceptance: a script outside the repo tests an agent with public imports only."""
    script = tmp_path / "app_test.py"
    script.write_text(STANDALONE, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.endswith(("_API_KEY", "_KEY"))}
    env.update({"HOME": str(tmp_path), "AGENT_FORGE_SKILLS_ENABLED": "false"})
    proc = subprocess.run(  # noqa: S603
        [sys.executable, str(script), str(tmp_path / "repo")],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert proc.stdout.strip().splitlines()[-1] == "completed True", proc.stderr[-3000:]
