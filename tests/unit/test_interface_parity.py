"""One config gives the same behavior in ``run``, terminal chat and Studio (ADR-063)."""

from __future__ import annotations

import importlib
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from agent_forge.acp.server import ACPServer
from agent_forge.agent.chat import ChatSessionRuntime, _agent_config_from_runtime, run_chat_repl
from agent_forge.agent.runner import build_agent_config
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.cli import main
from agent_forge.config import ForgeConfig
from agent_forge.error_catalog import describe_error
from agent_forge.llm.base import LLMResponse, Message, Role, TokenUsage, ToolCall
from agent_forge.model_preference import remember_model
from agent_forge.super_agent.supervisor import SUPERVISOR_ROLE
from agent_forge.tools import create_default_registry
from tests.unit.test_cli_chat_and_session import _ScriptedLLM, _WarmDummySandbox

if TYPE_CHECKING:
    from pathlib import Path

#: What an interface may set itself: the user's picks, and settings for unattended runs.
_INTERFACE_FIELDS = {"usage_notes", "approval_mode", "context_reset_tokens", "judge_enabled"}


def _config() -> ForgeConfig:
    return ForgeConfig.model_validate(
        {
            "hooks": {"pre_tool": [{"command": "echo no-tools-today >&2; exit 2"}]},
            "telemetry": {"otel_enabled": True},
            "context": {"enabled": False},
            "agent": {
                "input_cost_per_million": 7,
                "output_cost_per_million": 9,
                "max_cost_usd": 2,
                "context_reset_tokens": 5000,
                "judge_enabled": True,
            },
        }
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FORGE_ACP_PREFERENCES_FILE", str(tmp_path / "prefs.json"))
    folder = tmp_path / "repo"
    folder.mkdir()
    return folder


def _session(cfg: ForgeConfig, repo: Path) -> DevSession:
    return DevSession(
        repo_path=str(repo), provider=cfg.agent.default_provider, model=cfg.agent.default_model
    )


def test_every_interface_builds_the_same_run_settings(repo: Path, tmp_path: Path) -> None:
    cfg = _config()
    server = ACPServer(config=cfg, session_store=SessionStore(base_dir=tmp_path / "sessions"))
    acp = server._create_acp_session(session_id="s1", cwd=str(repo), mcp_servers={})
    run = build_agent_config(cfg, cfg.agent.default_provider, repo_path=repo)
    chat = _agent_config_from_runtime(cfg, _session(cfg, repo), approval_mode="auto")
    studio = server._build_session_config(acp)[1]

    def shared(config: Any) -> dict[str, Any]:
        return {k: v for k, v in asdict(config).items() if k not in _INTERFACE_FIELDS}

    assert shared(chat) == shared(run)
    assert shared(studio) == shared(run)
    assert run.hooks and run.otel_enabled and run.pricing_overrides
    assert run.judge_enabled and not chat.judge_enabled and not studio.judge_enabled

    acp.role = SUPERVISOR_ROLE
    assert server._build_session_config(acp)[1].hooks == []


def _runtime(repo: Path, tmp_path: Path, sandbox: Any, seen: list[list[Message]]) -> Any:
    def _respond(messages: list[Message]) -> LLMResponse:
        seen.append(list(messages))
        calls = (
            [ToolCall(id="c1", name="run_shell", arguments={"command": "touch made.txt"})]
            if len(seen) == 1
            else []
        )
        return LLMResponse(
            content="Done.",
            tool_calls=calls,
            usage=TokenUsage(1, 1, 2),
            finish_reason="tool_calls" if calls else "stop",
        )

    cfg = _config()
    cfg.telemetry.otel_enabled = False
    return ChatSessionRuntime(
        cfg,
        _session(cfg, repo),
        SessionStore(base_dir=tmp_path / "sessions"),
        sandbox_factory=lambda _cfg: sandbox,
        provider_factory=lambda _cfg, _name, _key: _ScriptedLLM(_respond),
        tools_factory=lambda: create_default_registry(load_plugins=False),
        api_key_resolver=lambda _cfg, _name: "test-key",
    )


@pytest.mark.asyncio
async def test_a_blocking_hook_stops_a_tool_call_in_terminal_chat(
    repo: Path, tmp_path: Path
) -> None:
    seen: list[list[Message]] = []
    runtime = _runtime(repo, tmp_path, _WarmDummySandbox(), seen)
    await runtime.run_turn("make a file")
    await runtime.close()
    tool_replies = [m.content for m in seen[1] if m.role == Role.TOOL]
    assert len(tool_replies) == 1
    assert "no-tools-today" in tool_replies[0]


@pytest.mark.asyncio
async def test_terminal_chat_runs_a_skill_by_name_as_studio_does(
    repo: Path, tmp_path: Path
) -> None:
    folder = repo / ".agents/skills/release-notes"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: release-notes\ndescription: Write notes.\n---\nSTEP-ONE-MARKER\n",
        encoding="utf-8",
    )
    runtime = _runtime(repo, tmp_path, _WarmDummySandbox(), [])
    result = await runtime.handle_slash_command("/release-notes for v1.2, don't guess")
    assert "STEP-ONE-MARKER" in result.payload["prompt"]
    assert result.payload["prompt"].endswith("for v1.2, don't guess")
    unknown = await runtime.handle_slash_command("/nope")
    assert "Unknown command" in unknown.output


@pytest.mark.asyncio
async def test_a_turn_that_cannot_start_does_not_end_the_conversation(
    repo: Path, tmp_path: Path
) -> None:
    class _BrokenSandbox(_WarmDummySandbox):
        async def start(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("the sandbox did not start")

    runtime = _runtime(repo, tmp_path, _BrokenSandbox(), [])
    typed = iter(["do it", "/cost", "/exit"])
    shown: list[str] = []
    await run_chat_repl(runtime, input_fn=lambda _p: next(typed), output_fn=shown.append)
    assert any(
        line.startswith("[failed] The agent's sandbox could not start\nthe sandbox did not start")
        for line in shown
    )
    assert "Ending chat session." in shown


def test_a_known_failure_keeps_the_command_line_advice_in_a_terminal() -> None:
    message = "OpenAI quota exhausted: check your plan, or choose another model with --model."
    info = describe_error(message, error_type="LLMRateLimitError")
    text = info.as_terminal_text(message)
    assert text.startswith("The model's quota is used up\n")
    assert text.endswith(f"Details: {message}")
    assert "--model" not in info.as_text()
    assert describe_error("odd").as_terminal_text("odd") == "odd"
    assert "Studio" not in info.as_text()


@pytest.mark.asyncio
async def test_a_model_picked_in_terminal_chat_is_the_next_one_in_studio(
    repo: Path, tmp_path: Path
) -> None:
    runtime = _runtime(repo, tmp_path, _WarmDummySandbox(), [])
    await runtime.handle_slash_command("/model anthropic/claude-haiku-5-5")
    server = ACPServer(config=ForgeConfig())
    assert server._default_session_provider() == "anthropic"
    assert server._default_session_model() == "claude-haiku-5-5"


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], "claude-haiku-5-5"),
        (["--provider", "gemini", "--model", "gemini-helium"], "gemini-helium"),
        (["--message", "hi"], "gemini-helium"),
    ],
)
def test_terminal_chat_starts_with_the_model_picked_in_studio(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], expected: str
) -> None:
    remember_model("anthropic", "claude-haiku-5-5")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    started: list[str] = []

    def _create(_cfg: Any, session: DevSession, *_a: Any, **_k: Any) -> Any:
        started.append(session.model)
        raise SystemExit(0)

    # By module: the package attribute ``chat`` may be the command.
    module = importlib.import_module("agent_forge.cli.chat")
    monkeypatch.setattr(module, "_create_chat_runtime", _create)
    base = ["chat", "--repo", str(repo), "--sessions-dir", str(tmp_path / "sessions")]
    CliRunner().invoke(main, [*base, *args])
    assert started == [expected]
