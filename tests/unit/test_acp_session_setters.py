"""Session config setters and session new/load edge cases in the ACP server (#609).

``approval_mode`` decides whether commands run without asking, so each value
and its interaction with access levels, read-only modes and the Super-Agent
role is pinned here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import ACPServer, ACPSession
from agent_forge.agent.session import SessionStore
from agent_forge.config import ForgeConfig, ProviderSettings
from agent_forge.super_agent.supervisor import SUPERVISOR_ROLE

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def server(tmp_path: Path) -> tuple[ACPServer, list[dict[str, Any]]]:
    cfg = ForgeConfig()
    cfg.providers = {
        "anthropic": ProviderSettings(default_model="claude-haiku-5-5"),
        "gemini": ProviderSettings(default_model=""),
    }
    srv = ACPServer(config=cfg, session_store=SessionStore(tmp_path / "sessions"))
    sent: list[dict[str, Any]] = []

    async def _capture(msg: dict[str, Any]) -> None:
        sent.append(msg)

    srv._send_json = _capture  # type: ignore[method-assign]
    return srv, sent


def _session(tmp_path: Path, **kwargs: Any) -> ACPSession:
    return ACPSession(session_id="sess_a", cwd=str(tmp_path), **kwargs)


# ── approval_mode ───────────────────────────────────────────────────────


def test_approval_auto_means_full_access(server: Any, tmp_path: Path) -> None:
    srv, _ = server
    session = _session(tmp_path)
    assert srv._apply_config_change(session, "approval_mode", "auto") is None
    assert session.approval_mode == "auto"
    assert session.permission_level == "full"
    assert session.mode_id == "code"


def test_approval_prompt_leaves_full_access(server: Any, tmp_path: Path) -> None:
    srv, _ = server
    session = _session(tmp_path)
    srv._apply_config_change(session, "approval_mode", "auto")
    assert srv._apply_config_change(session, "approval_mode", "prompt") is None
    assert session.approval_mode == "prompt"
    assert session.permission_level == "boundary"


def test_approval_prompt_keeps_a_lower_access_level(server: Any, tmp_path: Path) -> None:
    srv, _ = server
    session = _session(tmp_path, permission_level="review")
    srv._apply_config_change(session, "approval_mode", "prompt")
    assert session.permission_level == "review"


def test_approval_deny_is_the_ask_mode(server: Any, tmp_path: Path) -> None:
    srv, _ = server
    session = _session(tmp_path)
    assert srv._apply_config_change(session, "approval_mode", "deny") is None
    assert session.approval_mode == "deny"
    assert session.mode_id == "ask"


@pytest.mark.parametrize("value", ["yolo", "AUTO"])
def test_approval_rejects_unknown_values(server: Any, tmp_path: Path, value: str) -> None:
    srv, _ = server
    session = _session(tmp_path)
    assert srv._apply_config_change(session, "approval_mode", value) == (
        f"Unsupported approval_mode: {value!r}"
    )
    assert session.approval_mode == "prompt"


def test_super_agent_refuses_auto_approval(server: Any, tmp_path: Path) -> None:
    srv, _ = server
    session = _session(tmp_path, role=SUPERVISOR_ROLE)
    error = srv._apply_config_change(session, "approval_mode", "auto")
    assert error is not None
    assert "always asks before it merges" in error
    assert session.approval_mode == "prompt"
    # The access picker cannot get there either.
    srv._apply_config_change(session, "access", "full")
    assert session.approval_mode == "prompt"
    # Tightening still works.
    assert srv._apply_config_change(session, "approval_mode", "deny") is None
    assert session.approval_mode == "deny"


# ── execution_mode, provider, model, effort ─────────────────────────────


def test_execution_mode(server: Any, tmp_path: Path) -> None:
    srv, _ = server
    session = _session(tmp_path)
    assert srv._apply_config_change(session, "execution_mode", "code_mode") is None
    assert (session.execution_mode, session.mode_id) == ("code_mode", "code_mode")
    assert srv._apply_config_change(session, "execution_mode", "tool_calling") is None
    assert session.mode_id == "code"
    assert srv._apply_config_change(session, "execution_mode", "shell") == (
        "Unsupported execution_mode: 'shell'"
    )


def test_provider_sets_its_default_model(server: Any, tmp_path: Path) -> None:
    srv, _ = server
    session = _session(tmp_path, model="old-model")
    assert srv._apply_config_change(session, "provider", "anthropic") is None
    assert (session.provider, session.model) == ("anthropic", "claude-haiku-5-5")
    # A provider without a default model keeps the current one.
    srv._apply_config_change(session, "provider", "gemini")
    assert (session.provider, session.model) == ("gemini", "claude-haiku-5-5")
    assert srv._apply_config_change(session, "provider", "nope") == "Unknown provider: 'nope'"


def test_effort(server: Any, tmp_path: Path) -> None:
    srv, _ = server
    session = _session(tmp_path)
    assert srv._apply_config_change(session, "effort", "high") is None
    assert session.reasoning_effort == "high"
    assert srv._apply_config_change(session, "effort", "default") is None
    assert session.reasoning_effort == ""
    assert srv._apply_config_change(session, "effort", "ludicrous") is not None


@pytest.mark.parametrize(
    ("config_id", "value", "error"),
    [
        ("model", "", "Configuration value for 'model' must not be empty"),
        ("colour", "red", "Unknown configId: 'colour'"),
    ],
)
def test_config_errors(server: Any, tmp_path: Path, config_id: str, value: str, error: str) -> None:
    srv, _ = server
    assert srv._apply_config_change(_session(tmp_path), config_id, value) == error


async def test_set_config_option_reports_errors(server: Any, tmp_path: Path) -> None:
    srv, sent = server
    srv._sessions["sess_a"] = _session(tmp_path)
    await srv._handle_session_set_config_option(
        1, {"sessionId": "sess_a", "configId": "approval_mode", "value": "yolo"}
    )
    assert "Unsupported approval_mode" in sent[-1]["error"]["message"]
    await srv._handle_session_set_config_option(2, {"sessionId": "nope", "configId": "x"})
    assert "Unknown sessionId" in sent[-1]["error"]["message"]


# ── session/new and session/load ────────────────────────────────────────


async def test_new_session_needs_an_existing_folder(server: Any, tmp_path: Path) -> None:
    srv, sent = server
    await srv._handle_session_new(1, {"cwd": str(tmp_path / "missing")})
    assert "must be an existing directory" in sent[-1]["error"]["message"]
    await srv._handle_session_new(2, {})
    assert "must be an existing directory" in sent[-1]["error"]["message"]


async def test_new_worktree_session_outside_git_fails(server: Any, tmp_path: Path) -> None:
    srv, sent = server
    params = {"cwd": str(tmp_path), "_meta": {"agentForge": {"worktree": True}}}
    await srv._handle_session_new(1, params)
    assert "error" in sent[-1]
    assert srv._sessions == {}


async def test_load_of_a_live_session_updates_its_folder(server: Any, tmp_path: Path) -> None:
    srv, _ = server
    live = _session(tmp_path)
    srv._sessions["sess_a"] = live
    other = tmp_path / "other"
    other.mkdir()
    got = await srv._resolve_session_for_load(1, "sess_a", str(other), {})
    assert got is live
    assert live.cwd == str(other.resolve())


async def test_load_of_an_unknown_session_needs_a_folder(server: Any) -> None:
    srv, sent = server
    assert await srv._resolve_session_for_load(1, "sess_new", "", {}) is None
    assert "requires existing 'cwd'" in sent[-1]["error"]["message"]


async def test_load_of_an_unknown_session_creates_it(server: Any, tmp_path: Path) -> None:
    srv, _ = server
    got = await srv._resolve_session_for_load(1, "sess_new", str(tmp_path), {})
    assert got is not None
    assert got.session_id == "sess_new"
    assert got.cwd == str(tmp_path.resolve())


@pytest.mark.parametrize("raw", ["", "../etc", "sess a"])
async def test_load_rejects_bad_ids(server: Any, raw: str) -> None:
    srv, sent = server
    await srv._handle_session_load(1, {"sessionId": raw})
    assert "Invalid 'sessionId'" in sent[-1]["error"]["message"]
