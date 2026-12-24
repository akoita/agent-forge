"""Access levels (RFC-008): the composer picker, the rules behind Auto, and the gate."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp.server import ACPServer, ACPSession
from agent_forge.agent.approvals import ApprovalGate
from agent_forge.agent.permission_levels import (
    decide_by_level,
    find_hashed_lockfile,
    normalize_level,
)
from agent_forge.config import ForgeConfig
from agent_forge.tools import ReadFileTool, RunShellTool
from agent_forge.tools.sandbox_permission import RequestSandboxPermissionTool

if TYPE_CHECKING:
    from pathlib import Path

_REGISTRIES = "sandbox_network_registries"


# --- rules ------------------------------------------------------------------


@pytest.mark.parametrize("level", ["review", "boundary", "auto", "full"])
def test_closing_the_network_never_asks(level: str) -> None:
    assert decide_by_level(level, "sandbox_network_off", None) is not None


@pytest.mark.parametrize("level", ["review", "boundary"])
def test_ask_levels_never_allow_by_rule(level: str, tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("")
    assert decide_by_level(level, _REGISTRIES, tmp_path) is None


def test_auto_allows_registries_and_notes_pinning(tmp_path: Path) -> None:
    unpinned = decide_by_level("auto", _REGISTRIES, tmp_path)
    assert unpinned is not None
    assert "not pinned" in unpinned.note

    (tmp_path / "package-lock.json").write_text("{}")
    pinned = decide_by_level("auto", _REGISTRIES, tmp_path)
    assert pinned is not None
    assert pinned.note == "versions pinned by package-lock.json"


@pytest.mark.parametrize(
    "category",
    ["sandbox_network_open", "sandbox_network_allowlist", "git_push", "file_deletion"],
)
def test_auto_asks_about_everything_else(category: str, tmp_path: Path) -> None:
    assert decide_by_level("auto", category, tmp_path) is None


def test_full_allows_any_network_mode_but_nothing_else() -> None:
    assert decide_by_level("full", "sandbox_network_open", None) is not None
    assert decide_by_level("full", "git_push", None) is None
    assert decide_by_level("full", "file_deletion", None) is None


def test_requirements_with_hashes_count_as_pinned(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("flask==3.0 \\\n  --hash=sha256:abc\n")
    assert find_hashed_lockfile(tmp_path) == "requirements.txt"
    (tmp_path / "requirements.txt").write_text("flask>=3\n")
    assert find_hashed_lockfile(tmp_path) == ""


def test_unknown_level_is_refused() -> None:
    with pytest.raises(ValueError, match="Unknown access level"):
        normalize_level("yolo")


# --- gate -------------------------------------------------------------------


async def test_review_asks_before_every_side_effecting_call() -> None:
    asked: list[str] = []

    async def _cb(request: Any) -> bool:
        asked.append(request.category)
        return True

    gate = ApprovalGate(mode="prompt", callback=_cb, review_every_step=True)
    await gate.evaluate("run_shell", {"command": "ls"}, tool=RunShellTool())
    await gate.evaluate("read_file", {"path": "a"}, tool=ReadFileTool())

    assert asked == ["review_step"]


async def test_without_review_routine_commands_do_not_ask() -> None:
    gate = ApprovalGate(mode="prompt", callback=None)
    request, _ = await gate.evaluate("run_shell", {"command": "ls"}, tool=RunShellTool())
    assert request is None


# --- ACP session ------------------------------------------------------------


def _server_and_session(tmp_path: Path) -> tuple[ACPServer, ACPSession]:
    server = ACPServer(config=ForgeConfig())
    return server, ACPSession(session_id="s1", cwd=str(tmp_path))


def test_access_option_sets_the_approval_mode(tmp_path: Path) -> None:
    server, session = _server_and_session(tmp_path)

    assert server._apply_config_change(session, "access", "full") is None
    assert (session.permission_level, session.approval_mode) == ("full", "auto")

    assert server._apply_config_change(session, "access", "review") is None
    assert (session.permission_level, session.approval_mode) == ("review", "prompt")

    assert server._apply_config_change(session, "access", "nope") is not None


def test_read_only_mode_keeps_denying_whatever_the_level(tmp_path: Path) -> None:
    server, session = _server_and_session(tmp_path)
    server._apply_config_change(session, "mode", "ask")
    server._apply_config_change(session, "access", "full")

    assert session.approval_mode == "deny"
    server._apply_config_change(session, "mode", "code")
    assert session.approval_mode == "auto"


def test_old_autonomous_mode_maps_to_full_access(tmp_path: Path) -> None:
    server, session = _server_and_session(tmp_path)
    assert server._apply_config_change(session, "mode", "auto") is None
    assert (session.mode_id, session.permission_level, session.approval_mode) == (
        "code",
        "full",
        "auto",
    )


def test_config_options_offer_the_four_levels(tmp_path: Path) -> None:
    server, session = _server_and_session(tmp_path)
    options = server._session_modes_and_config(session)["configOptions"]
    access = next(o for o in options if o["id"] == "access")

    assert access["currentValue"] == "boundary"
    assert [o["value"] for o in access["options"]] == ["review", "boundary", "auto", "full"]
    assert not any(o["id"] == "approval_mode" for o in options)


async def test_auto_grants_registries_without_asking_and_records_it(tmp_path: Path) -> None:
    server, session = _server_and_session(tmp_path)
    server._apply_config_change(session, "access", "auto")

    async def _never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("Auto must not ask for registries")

    server._request_client = _never  # type: ignore[method-assign]
    gate = server._make_permission_gate(session)
    _, decision = await gate.evaluate(
        "request_sandbox_permission",
        {"mode": "registries", "reason": "install"},
        tool=RequestSandboxPermissionTool(),
    )

    assert decision is not None
    assert decision.approved
    assert session.auto_grants[0]["category"] == _REGISTRIES
    assert "not pinned" in session.auto_grants[0]["note"]


async def test_boundary_still_asks_for_registries(tmp_path: Path) -> None:
    server, session = _server_and_session(tmp_path)
    asked: list[str] = []

    async def _client(method: str, params: dict[str, Any], **_k: Any) -> Any:
        asked.append(method)
        return {"outcome": {"outcome": "selected", "optionId": "reject"}}

    server._request_client = _client  # type: ignore[method-assign]
    gate = server._make_permission_gate(session)
    _, decision = await gate.evaluate(
        "request_sandbox_permission",
        {"mode": "registries", "reason": "install"},
        tool=RequestSandboxPermissionTool(),
    )

    assert asked == ["session/request_permission"]
    assert decision is not None
    assert not decision.approved
    assert session.auto_grants == []


# --- workspace changes and registry tokens ------------------------------------


@pytest.mark.parametrize("category", ["file_deletion", "git_discard_changes", "git_clean"])
def test_auto_allows_workspace_changes_only_when_checkpoints_undo_them(category: str) -> None:
    grant = decide_by_level("auto", category, None, reversible=True)
    assert grant is not None
    assert grant.note == "a checkpoint can undo it"
    assert decide_by_level("auto", category, None, reversible=False) is None
    assert decide_by_level("boundary", category, None, reversible=True) is None


@pytest.mark.parametrize("category", ["git_push", "git_force_push", "git_reset_hard"])
def test_auto_still_asks_about_history_and_pushes(category: str) -> None:
    assert decide_by_level("auto", category, None, reversible=True) is None


def test_auto_asks_for_registries_when_a_publish_token_is_present(tmp_path: Path) -> None:
    (tmp_path / ".npmrc").write_text("//registry.npmjs.org/:_authToken=abc\n")
    assert decide_by_level("auto", _REGISTRIES, tmp_path) is None
    assert decide_by_level("full", _REGISTRIES, tmp_path) is not None


def test_studio_opens_a_terminal_chat_at_the_level_picked_there(tmp_path: Path) -> None:
    from agent_forge.agent.access import AccessState, save_access
    from agent_forge.agent.session import DevSession, SessionStore

    store = SessionStore(base_dir=tmp_path / "sessions")
    picked = DevSession(repo_path=str(tmp_path), provider="anthropic", model="m")
    save_access(picked, AccessState("auto", {"file_deletion"}, ["rm a*"]))
    # The terminal's own default mode is not a choice of Full access in Studio.
    unpicked = DevSession(
        repo_path=str(tmp_path), provider="anthropic", model="m", approval_mode="auto"
    )
    for dev in (picked, unpicked):
        store.save(dev)
    server = ACPServer(session_store=store, approval_mode="prompt")

    opened = server._restore_acp_session(
        session_id=picked.id, raw_cwd=str(tmp_path), incoming_mcp={}
    )
    assert opened is not None
    assert (opened.permission_level, opened.allowed_categories) == ("auto", {"file_deletion"})
    assert opened.allowed_command_patterns == ["rm a*"]
    other = server._restore_acp_session(
        session_id=unpicked.id, raw_cwd=str(tmp_path), incoming_mcp={}
    )
    assert other is not None
    assert other.permission_level == "boundary"
