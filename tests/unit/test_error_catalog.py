"""Error messages with recovery actions (#328)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from agent_forge.acp.protocol import map_stream_event_to_acp_updates
from agent_forge.error_catalog import describe_error, strip_cli_advice
from agent_forge.llm.errors import retries_exhausted_message
from agent_forge.orchestration.event_stream import StreamEvent

if TYPE_CHECKING:
    from pathlib import Path

_CLI_FLAG = re.compile(r"(?<![\w-])--[a-z]")


def _quota_message() -> str:
    resp = httpx.Response(
        429,
        json={"error": {"message": "You exceeded your current quota, please check your plan"}},
    )
    return retries_exhausted_message("OpenAI", resp, 3)


@pytest.mark.parametrize(
    ("message", "error_type", "code", "actions"),
    [
        (_quota_message(), "LLMRateLimitError", "quota_exhausted", ["switch_model"]),
        (
            "Anthropic API error (HTTP 400): Your credit balance is too low to access the "
            "Anthropic API. Please go to Plans & Billing to upgrade or purchase credits.",
            "LLMError",
            "out_of_credit",
            ["switch_provider", "switch_model"],
        ),
        (
            retries_exhausted_message(
                "OpenAI",
                httpx.Response(
                    429,
                    json={
                        "error": {
                            "message": "You have no credits remaining.",
                            "code": "credit_balance_exhausted",
                        }
                    },
                ),
                3,
            ),
            "LLMRateLimitError",
            "out_of_credit",
            ["switch_provider"],
        ),
        (
            "Anthropic rate limit exceeded after 5 retries. Try again later, "
            "or choose another model with --model.",
            "LLMRateLimitError",
            "rate_limited",
            ["retry"],
        ),
        (
            "Anthropic authentication failed (HTTP 401). Check your ANTHROPIC_API_KEY.",
            "LLMAuthError",
            "invalid_key",
            ["add_key", "switch_provider"],
        ),
        (
            "Anthropic refused the request (HTTP 403): Access restricted by network policy. "
            "The key may still be valid: a network policy, region or key permission can "
            "cause this. Check ANTHROPIC_API_KEY and where the request comes from.",
            "LLMAuthError",
            "request_refused",
            ["switch_provider", "add_key"],
        ),
        (
            "Missing API key environment variable 'GEMINI_API_KEY' for 'gemini'",
            "RuntimeError",
            "missing_key",
            ["add_key", "switch_provider"],
        ),
        (
            "No API key for provider 'anthropic'. Add one in Studio (API keys) "
            "or set the ANTHROPIC_API_KEY environment variable.",
            "RuntimeError",
            "missing_key",
            ["add_key", "switch_provider"],
        ),
        ("All connection attempts failed", "LLMTimeoutError", "network", ["retry"]),
        ("[Errno 111] Connection refused", "ConnectError", "network", ["retry"]),
        (
            "Sandbox image 'agent-forge-sandbox:latest' is not available locally and could "
            "not be pulled. Build it with `make build-sandbox`, pass --sandbox-image, or use "
            "--sandbox-backend bwrap. Docker said: 404",
            "SandboxStartupError",
            "sandbox_image",
            ["retry"],
        ),
        (
            "Error while fetching server API version: ('Connection aborted.', "
            "ConnectionRefusedError(111, 'Connection refused'))",
            "",
            "docker_down",
            ["retry"],
        ),
        (
            "Error while fetching server API version: ('Connection aborted.', "
            "FileNotFoundError(2, 'No such file or directory'))",
            "DockerException",
            "docker_down",
            ["retry"],
        ),
        (
            "Error while fetching server API version: ('Connection aborted.', "
            "PermissionError(13, 'Permission denied')) unix:///var/run/docker.sock",
            "DockerException",
            "docker_permission",
            ["retry"],
        ),
        (
            "Failed to start sandbox container after 3 attempts: 400 Client Error: invalid "
            "mount config for type bind: bind source path does not exist: /home/x/repo",
            "SandboxStartupError",
            "sandbox_mount",
            ["retry"],
        ),
        (
            "Sandbox setup_command failed (exit 2): npm ERR! missing script",
            "SandboxStartupError",
            "sandbox_setup",
            ["retry"],
        ),
        (
            "Docker container failed to start: exit 1",
            "SandboxStartupError",
            "sandbox_start",
            ["retry"],
        ),
        (
            "Could not reach Anthropic at http://127.0.0.1:9/v1: All connection attempts failed",
            "LLMConnectionError",
            "network",
            ["retry"],
        ),
        ("prompt is too long: 210000 tokens > 200000", "LLMResponseError", "context_overflow", []),
        (
            "Claude declined this request (refusal category: cyber).",
            "LLMRefusalError",
            "refused",
            ["switch_model", "retry"],
        ),
        ("boom", "ValueError", "unknown", ["retry"]),
    ],
)
def test_known_errors_get_a_title_cause_and_actions(
    message: str, error_type: str, code: str, actions: list[str]
) -> None:
    info = describe_error(message, error_type=error_type)
    assert info.code == code
    assert info.title and info.cause
    assert set(actions) <= set(info.actions)
    meta = info.to_meta()
    assert all(a["label"] for a in meta["actions"])
    # No Studio-facing text tells the user to pass a CLI flag.
    for text in (meta["title"], meta["cause"], meta["detail"], info.as_text()):
        assert not _CLI_FLAG.search(text), text


def test_keys_are_named_in_the_cause() -> None:
    info = describe_error("Anthropic authentication failed (HTTP 401). Check ANTHROPIC_API_KEY.")
    assert "ANTHROPIC_API_KEY" in info.cause
    assert "Replace the key" in info.cause


def test_strip_cli_advice_keeps_the_provider_explanation() -> None:
    assert strip_cli_advice(_quota_message()) == (
        "OpenAI quota exhausted: You exceeded your current quota, please check your plan."
    )


def test_failed_run_text_is_marked_for_clients_that_show_a_card() -> None:
    event = StreamEvent(
        seq=1,
        type="run.failed",
        run_id="r",
        timestamp="2026-12-01T00:00:00+00:00",
        data={"error": _quota_message(), "error_type": "LLMRateLimitError"},
    )
    [payload] = map_stream_event_to_acp_updates(event, "s")
    update = payload["update"]
    assert update["_meta"] == {"agentForge": {"runError": True}}
    assert update["content"]["text"].startswith("The model's quota is used up.")
    assert "--model" not in update["content"]["text"]


@pytest.mark.asyncio
async def test_failed_turn_links_its_journal_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from agent_forge.acp.server import ACPServer, ACPSession
    from agent_forge.agent import persistence
    from agent_forge.agent.core import react_loop
    from agent_forge.agent.models import AgentConfig, AgentRun, RunState
    from agent_forge.llm.errors import LLMAuthError

    monkeypatch.setattr(persistence, "_default_runs_dir", lambda: tmp_path / "runs")
    run = AgentRun(task="go", repo_path=str(tmp_path), config=AgentConfig())
    llm = AsyncMock()
    llm.complete.side_effect = LLMAuthError(
        "Anthropic authentication failed (HTTP 401). Check your ANTHROPIC_API_KEY."
    )
    tools = MagicMock()
    tools.list_definitions.return_value = []
    await react_loop(run, llm, tools, AsyncMock())
    assert run.state == RunState.FAILED

    state: dict[str, Any] = {"error_type": "LLMAuthError"}
    meta = ACPServer()._turn_end_meta(run, ACPSession(session_id="s", cwd=str(tmp_path)), state)
    error = meta["agentForge"]["error"]
    assert error["code"] == "invalid_key"
    assert error["runId"] == run.id
    assert error["journal"]["path"].endswith(f"{run.id}/journal.jsonl")
    assert isinstance(error["journal"]["seq"], int)
    assert "receipt" not in meta["agentForge"]


def test_budget_stop_is_agent_forge_limit_with_continue() -> None:
    info = describe_error("Token budget exceeded")
    assert info.code == "budget"
    assert "agent-forge" in info.title
    assert "not your provider" in info.cause
    assert info.actions[0] == "continue"
    assert describe_error("Max iterations reached").title.startswith(
        "Stopped at agent-forge's step limit"
    )


def test_missing_bundled_image_offers_a_build_and_names_the_image() -> None:
    message = (
        "Sandbox image 'agent-forge-sandbox:node' is not available locally and could not be "
        "pulled. Build it with `make build-sandbox-node` in the agent-forge checkout, pass "
        "--sandbox-image, or use --sandbox-backend bwrap. Docker said: 404 Client Error: "
        'Not Found ("No such image: agent-forge-sandbox:node")'
    )
    info = describe_error(message, error_type="SandboxStartupError")
    assert info.code == "sandbox_image"
    assert info.actions[0] == "build_image"
    assert info.image == "agent-forge-sandbox:node"
    assert "agent-forge-sandbox:node" in info.cause
    meta = info.to_meta()
    assert meta["image"] == "agent-forge-sandbox:node"
    assert meta["actions"][0] == {"id": "build_image", "label": "Build the sandbox image"}


def test_missing_custom_image_is_not_offered_a_build() -> None:
    info = describe_error(
        '404 Client Error: Not Found ("No such image: acme/tools")',
        error_type="SandboxStartupError",
    )
    assert info.code == "sandbox_image"
    assert info.image == "acme/tools:latest"
    assert "build_image" not in info.actions


def test_unknown_sandbox_failure_shows_dockers_reason() -> None:
    info = describe_error(
        "Failed to start sandbox container after 3 attempts: 500 Server Error: "
        "driver failed programming external connectivity",
        error_type="SandboxStartupError",
    )
    assert info.code == "sandbox_start"
    assert "driver failed programming external connectivity" in info.cause


def test_out_of_date_bundled_image_offers_the_build() -> None:
    from agent_forge.error_catalog import describe_error

    info = describe_error(
        "Sandbox image 'agent-forge-sandbox:go' is out of date: it was built from an older "
        "Dockerfile than this agent-forge version ships.",
        error_type="SandboxStartupError",
    )
    assert info.code == "sandbox_image"
    assert info.title == "The sandbox image is out of date"
    assert info.image == "agent-forge-sandbox:go"
    assert info.actions[0] == "build_image"


def test_strip_cli_advice_keeps_a_message_that_only_quotes_a_command() -> None:
    message = "Could not install the tools: git ls-remote --tags --refs failed: exit code 128"

    assert strip_cli_advice(message) == message
    assert describe_error(message).detail == message
