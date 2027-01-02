"""Shared test fixtures for Agent Forge."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.llm.base import LLMResponse, TokenUsage
from agent_forge.tools import create_default_registry

if TYPE_CHECKING:
    from collections.abc import Iterator

    from agent_forge.llm.base import LLMProvider
    from agent_forge.tools.base import ToolRegistry


# ---------------------------------------------------------------------------
# Custom Markers
# ---------------------------------------------------------------------------


def pytest_configure(config: pytest.Config) -> None:
    """Register custom markers to suppress warnings."""
    config.addinivalue_line("markers", "e2e: end-to-end tests (require GEMINI_API_KEY + Docker)")
    config.addinivalue_line("markers", "integration: integration tests (require Docker)")


# ---------------------------------------------------------------------------
# Shared Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_credentials_file(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep keys a developer saved from Studio or exported out of every test."""
    for env_name in (
        "GEMINI_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "DEEPSEEK_API_KEY",
        "MISTRAL_API_KEY",
        "MOONSHOT_API_KEY",
        "GITHUB_TOKEN",
        "GH_TOKEN",
    ):
        monkeypatch.delenv(env_name, raising=False)
    path = tmp_path_factory.mktemp("credentials") / "credentials.json"
    # The host credential store (`agent-forge auth login`) lives here.
    # Modules import the folder by name, so each one's copy moves too: a test must not
    # write to the developer's folder, nor read what an earlier test run left there.
    for name, module in list(sys.modules.items()):
        if name.startswith("agent_forge") and hasattr(module, "USER_CONFIG_DIR"):
            monkeypatch.setattr(module, "USER_CONFIG_DIR", path.parent / "user-config")
    monkeypatch.setenv("AGENT_FORGE_CREDENTIALS_FILE", str(path))
    monkeypatch.setenv("AGENT_FORGE_STUDIO_LAYOUT_FILE", str(path.parent / "studio-layout.json"))
    monkeypatch.setenv("AGENT_FORGE_STUDIO_CONVERSATIONS_DIR", str(path.parent / "conversations"))
    monkeypatch.setenv(
        "AGENT_FORGE_STUDIO_BROWSERS_FILE", str(path.parent / "studio-browsers.json")
    )
    monkeypatch.setenv("AGENT_FORGE_CONNECTIONS_FILE", str(path.parent / "connections.json"))
    monkeypatch.setenv("AGENT_FORGE_CHECKPOINT_DIR", str(path.parent / "checkpoints"))
    monkeypatch.setenv("AGENT_FORGE_STAGING_DIR", str(path.parent / "staging"))
    monkeypatch.setenv(
        "AGENT_FORGE_ACP_PREFERENCES_FILE", str(path.parent / "acp-preferences.json")
    )


@pytest.fixture
def sample_repo_path() -> str:
    """Path to the sample repository used in E2E tests."""
    return "tests/fixtures/sample_repo"


@pytest.fixture
def agent_config() -> AgentConfig:
    """Default agent configuration for tests."""
    return AgentConfig(
        max_iterations=5,
        max_tokens_per_run=50_000,
        model="gemini-3.1-flash-lite-preview",
        provider="gemini",
        temperature=0.0,
    )


@pytest.fixture
def agent_run(agent_config: AgentConfig, tmp_path: object) -> AgentRun:
    """A fresh AgentRun instance for testing."""
    return AgentRun(
        task="Test task",
        repo_path=str(tmp_path),
        config=agent_config,
    )


@pytest.fixture
def mock_llm() -> LLMProvider:
    """A mock LLM provider that returns a stop response by default."""
    llm = AsyncMock(spec=["complete", "stream", "close"])
    llm.complete.return_value = LLMResponse(
        content="Task completed successfully.",
        model="test-model",
        finish_reason="stop",
        tool_calls=[],
        usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
    )
    return llm


@pytest.fixture
def tool_registry() -> ToolRegistry:
    """A fully populated tool registry with all built-in tools."""
    return create_default_registry(load_plugins=False)


@pytest.fixture(autouse=True)
def _docker_mounts_accepted(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Accept a mocked container's mounts: a mock cannot answer the mount check.

    A test that is about the check asks for the ``real_mount_check`` fixture.
    Tests under ``integration`` and ``e2e`` use a real daemon and keep the check.
    """
    real_docker = {"integration", "e2e"} & set(request.node.path.parts)
    if real_docker or "real_mount_check" in request.fixturenames:
        return
    monkeypatch.setattr(
        "agent_forge.sandbox.docker.DockerSandbox._confirm_mounts", AsyncMock(return_value=None)
    )


@pytest.fixture
def real_mount_check() -> None:
    """Keep the Docker sandbox's mount check in this test."""


@pytest.fixture(autouse=True)
def _no_recorded_project_folders() -> Iterator[None]:
    """Each test starts with no folder recorded as writable by a sandbox, and its own PATH."""
    from agent_forge import host_programs, linked_folders

    linked_folders.forget_linked_folders()
    host_programs.forget_writable_folders()
    yield
    host_programs.forget_writable_folders()
