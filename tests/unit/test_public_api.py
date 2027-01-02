"""Compatibility test for the public Python API (#287).

Fails when a name exported from ``agent_forge`` disappears or its signature
changes. If the change is intended, regenerate the snapshot with
``UPDATE_PUBLIC_API=1 pytest tests/unit/test_public_api.py`` and note the
break in CHANGELOG.md.
"""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import agent_forge

SNAPSHOT = Path(__file__).with_name("public_api_snapshot.json")


def _describe(obj: object) -> dict[str, object]:
    if inspect.isclass(obj):
        methods = {}
        for name, member in sorted(vars(obj).items()):
            if name.startswith("_") and name != "__init__":
                continue
            target = member.fget if isinstance(member, property) else member
            if isinstance(target, (staticmethod, classmethod)):
                target = target.__func__
            if callable(target):
                try:
                    methods[name] = str(inspect.signature(target))
                except (TypeError, ValueError):
                    methods[name] = "?"
            elif isinstance(member, property):
                methods[name] = "property"
        return {"kind": "class", "members": methods}
    if callable(obj):
        return {"kind": "function", "signature": str(inspect.signature(obj))}
    return {"kind": type(obj).__name__}


def _current() -> dict[str, object]:
    import agent_forge.scoring as scoring
    import agent_forge.stream as stream
    import agent_forge.testing as testing

    current = {
        name: _describe(getattr(agent_forge, name))
        for name in [n for n in agent_forge.__all__ if n != "__version__"]
    }
    # The test helpers and stream events are public too (ADR-050).
    current.update({f"testing.{n}": _describe(getattr(testing, n)) for n in testing.__all__})
    current.update({f"stream.{n}": _describe(getattr(stream, n)) for n in stream.__all__})
    current.update({f"scoring.{n}": _describe(getattr(scoring, n)) for n in scoring.__all__})
    return current


def test_public_api_matches_snapshot() -> None:
    current = _current()
    if os.environ.get("UPDATE_PUBLIC_API"):
        SNAPSHOT.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    missing = sorted(set(expected) - set(current))
    assert not missing, f"Public names removed: {missing}"
    changed = sorted(n for n in expected if expected[n] != current[n])
    assert not changed, f"Public signatures changed: {changed}. See this file's docstring."


def test_every_public_name_resolves() -> None:
    for name in agent_forge.__all__:
        assert getattr(agent_forge, name) is not None
    assert set([n for n in agent_forge.__all__ if n != "__version__"]) == set(agent_forge._PUBLIC)


STANDALONE = textwrap.dedent(
    '''
    """A host program that uses only `agent_forge` top-level imports."""
    import asyncio, os, subprocess, sys
    from pathlib import Path

    from agent_forge import (
        Agent, ExecResult, FileSessionStore, LLMProvider, LLMResponse, Sandbox,
        TokenUsage, ToolCall, replay_journal,
    )

    class ScriptedModel(LLMProvider):
        """Writes the fix, then stops."""
        def __init__(self):
            self.turn = 0
        async def complete(self, messages, tools=None, config=None):
            self.turn += 1
            if self.turn == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[ToolCall(id="w1", name="write_file", arguments={
                        "path": "calc.py", "content": "def add(a, b):\\n    return a + b\\n"})],
                    usage=TokenUsage(10, 10, 20), finish_reason="tool_calls")
            return LLMResponse(content="Fixed add().", tool_calls=[],
                               usage=TokenUsage(10, 5, 15), finish_reason="stop")
        async def stream(self, messages, tools=None, config=None):
            yield await self.complete(messages, tools, config)

    class FolderSandbox(Sandbox):
        """Test stand-in: maps /workspace onto a folder. Not isolated."""
        root = None
        async def start(self, repo_path, config=None):
            self.root = Path(repo_path)
        def _path(self, path):
            return self.root / str(path).replace("/workspace", "", 1).lstrip("/")
        async def exec(self, command, *, timeout_seconds=30):
            command = command.replace("/workspace", str(self.root))
            p = subprocess.run(["bash", "-c", command], cwd=self.root, capture_output=True,
                               text=True, timeout=timeout_seconds)
            return ExecResult(exit_code=p.returncode, stdout=p.stdout, stderr=p.stderr)
        async def read_file(self, path):
            return self._path(path).read_text()
        async def write_file(self, path, content):
            target = self._path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        async def stop(self):
            pass
        async def is_alive(self):
            return self.root is not None

    repo, store = Path(sys.argv[1]), Path(sys.argv[2])
    agent = Agent(
        provider="anthropic", model="claude-haiku-5-5", api_key="unused",
        sandbox_factory=lambda cfg: FolderSandbox(),
        provider_factory=lambda provider, key: ScriptedModel(),
        session_store=FileSessionStore(store),
        max_iterations=4,
    )
    check = "python3 -c 'from calc import add; assert add(2, 3) == 5'"
    result = agent.run_sync("Fix add()", repo=repo, verify_command=check)
    replay = replay_journal(result.run_id, base_dir=store)
    if result.state != "completed":
        print(replay.actions, replay.verification, file=sys.stderr)
    print(result.state, result.verified, "calc.py" in result.patch, replay.entry_count > 0)
    '''
)


def test_standalone_script_runs_a_verified_run(tmp_path: Path) -> None:
    """Acceptance: a script outside the repo drives a verified run via public imports."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)  # noqa: S603
    subprocess.run([*git, "add", "-A"], check=True)  # noqa: S603
    subprocess.run([*git, "commit", "-qm", "init"], check=True)  # noqa: S603
    script = tmp_path / "host.py"
    script.write_text(STANDALONE, encoding="utf-8")
    env = {**os.environ, "HOME": str(tmp_path), "AGENT_FORGE_SKILLS_ENABLED": "false"}
    proc = subprocess.run(  # noqa: S603
        [sys.executable, str(script), str(repo), str(tmp_path / "store")],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert proc.stdout.strip().splitlines()[-1] == "completed True True True", proc.stderr[-6000:]
    # The caller's repository is untouched: the agent worked on a scratch copy.
    assert "a - b" in (repo / "calc.py").read_text(encoding="utf-8")
