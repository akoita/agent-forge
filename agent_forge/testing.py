"""Test helpers for apps built on Agent Forge (#569).

Run an :class:`agent_forge.Agent` in your own tests without a model key or a
real sandbox::

    from agent_forge import Agent
    from agent_forge.testing import FolderSandbox, ScriptedModel, call, init_repo, reply

    model = ScriptedModel([
        call("write_file", path="calc.py", content="def add(a, b):\\n    return a + b\\n"),
        reply("Fixed add()."),
    ])
    agent = Agent(
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        api_key="unused",
    )
    result = agent.run_sync("Fix add()", repo=init_repo(tmp_path, {"calc.py": "..."}),
                            verify_command="python3 -c 'import calc'")
    assert result.verified
    assert model.tool_calls_made == ["write_file"]

:class:`FolderSandbox` runs commands directly on the host, in the folder the
run works on. It is **not isolated** and exists for tests only: never use it
for a real model.
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.host_programs import program_path
from agent_forge.llm.base import (
    LLMConfig,
    LLMProvider,
    LLMResponse,
    Message,
    TokenUsage,
    ToolCall,
    ToolDefinition,
)
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

__all__ = [
    "FolderSandbox",
    "ScriptExhaustedError",
    "ScriptedModel",
    "Step",
    "call",
    "calls",
    "init_repo",
    "reply",
]

_DEFAULT_USAGE = TokenUsage(10, 10, 20)
_ids = itertools.count(1)


class ScriptExhaustedError(RuntimeError):
    """The agent asked the scripted model for more steps than the script has."""


@dataclass(frozen=True)
class Step:
    """One scripted model turn: some text, some tool calls, or both.

    Attributes:
        text: What the model says. A step without tool calls ends the run.
        tool_calls: Tools the model calls, as ``(name, arguments)`` pairs.
        usage: Token usage reported for the turn.
    """

    text: str = ""
    tool_calls: tuple[tuple[str, dict[str, Any]], ...] = ()
    usage: TokenUsage = field(default_factory=lambda: _DEFAULT_USAGE)

    def to_response(self, model: str) -> LLMResponse:
        """Build the :class:`LLMResponse` the agent loop receives."""
        calls = [
            ToolCall(id=f"call_{next(_ids)}", name=name, arguments=dict(args))
            for name, args in self.tool_calls
        ]
        return LLMResponse(
            content=self.text,
            tool_calls=calls,
            usage=self.usage,
            model=model,
            finish_reason="tool_calls" if calls else "stop",
        )


def reply(text: str) -> Step:
    """A step where the model answers with *text* and calls no tool, ending the run."""
    return Step(text=text)


def call(tool: str, /, **arguments: Any) -> Step:
    """A step where the model calls *tool* with *arguments*."""
    return Step(tool_calls=((tool, arguments),))


def calls(*steps: Step, text: str = "") -> Step:
    """Merge several :func:`call` steps into one turn with parallel tool calls."""
    merged = tuple(pair for step in steps for pair in step.tool_calls)
    return Step(text=text, tool_calls=merged)


#: A script entry: a fixed step, or a function of the messages so far.
ScriptEntry = Step | Callable[[list[Message]], "Step | LLMResponse"]


class ScriptedModel(LLMProvider):
    """A model that replays a script, for tests that need no key.

    Each model call takes the next entry. An entry is a :class:`Step` (see
    :func:`reply`, :func:`call`, :func:`calls`) or a function that receives the
    messages so far and returns a :class:`Step` or an :class:`LLMResponse`.

    Args:
        script: The entries, in order.
        model: The model id reported in responses.

    Attributes:
        requests: The messages the agent sent on each call, for assertions.
        tools_offered: The tool names offered on each call.
    """

    def __init__(self, script: Sequence[ScriptEntry], *, model: str = "scripted") -> None:
        """Replay *script*."""
        self._script = list(script)
        self._position = 0
        self.model = model
        self.requests: list[list[Message]] = []
        self.tools_offered: list[list[str]] = []
        self._responses: list[LLMResponse] = []

    def factory(self, *_args: Any) -> ScriptedModel:
        """Return this model; pass as ``Agent(provider_factory=model.factory)``.

        The same instance serves every run of the agent, so the script continues
        across runs and session turns.
        """
        return self

    @property
    def remaining(self) -> int:
        """Entries not used yet."""
        return len(self._script) - self._position

    @property
    def tool_calls_made(self) -> list[str]:
        """Names of the tools the script has called so far, in order."""
        return [tc.name for r in self._responses for tc in r.tool_calls]

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse:
        """Return the next scripted response."""
        del config
        self.requests.append(list(messages))
        self.tools_offered.append([t.name for t in tools or []])
        if self._position >= len(self._script):
            msg = (
                f"ScriptedModel ran out of steps: the agent asked for step "
                f"{self._position + 1}, but the script has {len(self._script)}."
            )
            raise ScriptExhaustedError(msg)
        entry = self._script[self._position]
        self._position += 1
        produced: Any = entry if isinstance(entry, Step) else entry(list(messages))
        if inspect.isawaitable(produced):
            produced = await produced
        response = (
            produced if isinstance(produced, LLMResponse) else produced.to_response(self.model)
        )
        self._responses.append(response)
        return response

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]:
        """Yield the next scripted response as a single chunk."""
        yield await self.complete(messages, tools, config)


class FolderSandbox(Sandbox):
    """Test stand-in sandbox that runs commands on the host, in the run's folder.

    Paths under ``/workspace`` map onto that folder. It is **not isolated**: no
    network or resource limits apply. Use it only with a scripted model in tests.
    """

    def __init__(self, config: SandboxConfig | None = None) -> None:
        """Create the stand-in; *config* is kept for the workspace root only."""
        self._config = config
        self.root: Path | None = None
        self.commands: list[str] = []

    @classmethod
    def factory(cls, config: SandboxConfig) -> FolderSandbox:
        """Pass as ``Agent(sandbox_factory=FolderSandbox.factory)``."""
        return cls(config)

    @property
    def workspace_root(self) -> str:
        """Commands see the workspace at ``/workspace``, mapped onto the folder."""
        return "/workspace"

    def _path(self, path: str) -> Path:
        if self.root is None:
            msg = "FolderSandbox is not started"
            raise RuntimeError(msg)
        relative = str(path).removeprefix("/workspace").lstrip("/")
        target = (self.root / relative).resolve()
        if not target.is_relative_to(self.root.resolve()):
            msg = f"Path must be within the workspace: '{path}'"
            raise ValueError(msg)
        return target

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Use *repo_path* as the workspace."""
        if config is not None:
            self._config = config
        self.root = Path(repo_path)

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        """Run *command* with ``bash -c`` in the workspace folder."""
        root = self._path("")
        self.commands.append(command)
        mapped = command.replace("/workspace", str(root))

        def _run() -> ExecResult:
            try:
                proc = subprocess.run(  # noqa: S603 - test-only stand-in
                    [program_path("bash"), "-c", mapped],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return ExecResult(exit_code=124, stdout="", stderr="timed out")
            return ExecResult(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)

        return await asyncio.to_thread(_run)

    async def read_file(self, path: str) -> str:
        """Read a workspace file."""
        return self._path(path).read_text(encoding="utf-8")

    async def write_file(self, path: str, content: str) -> None:
        """Write a workspace file, creating folders as needed."""
        target = self._path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    async def stop(self) -> None:
        """Nothing to stop."""

    async def is_alive(self) -> bool:
        """Whether :meth:`start` ran."""
        return self.root is not None


def init_repo(path: str | Path, files: Mapping[str, str | bytes]) -> Path:
    """Create a Git repository at *path* with *files* committed, and return it.

    Args:
        path: Folder to create (parents too). It may already exist.
        files: Relative path to content.
    """
    repo = Path(path)
    repo.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    git = [
        program_path("git"),
        "-C",
        str(repo),
        "-c",
        "user.email=test@example.com",
        "-c",
        "user.name=test",
    ]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)  # noqa: S603
    subprocess.run([*git, "add", "-A"], check=True)  # noqa: S603
    subprocess.run([*git, "commit", "-qm", "initial", "--allow-empty"], check=True)  # noqa: S603
    return repo
