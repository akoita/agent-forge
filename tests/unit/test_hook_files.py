"""Cross-agent ``hooks.json`` files and standard event and tool names (#625)."""

from __future__ import annotations

import asyncio
import json
import sys
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from agent_forge.agent.approvals import ApprovalGate
from agent_forge.agent.budget import CancellationToken
from agent_forge.agent.hook_compat import (
    from_standard_input,
    load_hooks_file,
    parse_hooks_document,
    to_standard_payload,
)
from agent_forge.agent.hooks import HookRunner, hooks_from_specs
from agent_forge.agent.session import DevSession
from agent_forge.config import ForgeConfig, HooksSettings, load_config
from agent_forge.orchestration.events import EventBus
from agent_forge.plugins import hooks_for
from agent_forge.plugins.inventory import build_inventory
from agent_forge.sandbox.base import PROTECTED_WORKSPACE_PATHS

if TYPE_CHECKING:
    from pathlib import Path

PY = sys.executable


def _doc(event: str, command: str, matcher: str = "") -> dict[str, Any]:
    group: dict[str, Any] = {"hooks": [{"type": "command", "command": command, "timeout": 5}]}
    if matcher:
        group["matcher"] = matcher
    return {"hooks": {event: [group]}}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    (path / ".agent-forge").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(path))
    return path


@pytest.mark.parametrize(
    ("name", "event"),
    [
        ("PreToolUse", "pre_tool"),
        ("pre-tool-use", "pre_tool"),
        ("preToolUse", "pre_tool"),
        ("PostToolUse", "post_tool"),
        ("SessionStart", "session_start"),
        ("session-end", "session_end"),
        ("Stop", "stop"),
    ],
)
def test_event_names_of_each_agent_map_to_ours(name: str, event: str) -> None:
    specs, notes = parse_hooks_document(_doc(name, "true", "Bash"), source="f")
    assert notes == []
    assert specs == [
        {
            "event": event,
            "command": "true",
            "matcher": "Bash",
            "wire": "standard",
            "source": "f",
            "timeout_seconds": 5.0,
        }
    ]


def test_unsupported_events_and_handlers_are_reported_and_skipped() -> None:
    doc = {
        "hooks": {
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "x"}]}],
            "Stop": [{"hooks": [{"type": "prompt", "prompt": "Is it done?"}]}],
            "preToolUse": [{"type": "command", "bash": "./flat.sh", "timeoutSec": 9}],
        }
    }
    specs, notes = parse_hooks_document(doc, source="f")
    assert [(s["event"], s["command"], s["timeout_seconds"]) for s in specs] == [
        ("pre_tool", "./flat.sh", 9.0)
    ]
    assert len(notes) == 2
    assert "UserPromptSubmit" in notes[0]
    assert parse_hooks_document([], source="f") == ([], ["f: no 'hooks' object, ignored"])


def test_a_broken_file_is_a_note_not_a_crash(tmp_path: Path) -> None:
    assert load_hooks_file(tmp_path / "missing.json") == ([], [])
    bad = tmp_path / "hooks.json"
    bad.write_text("{nope", encoding="utf-8")
    specs, notes = load_hooks_file(bad, source="mine")
    assert specs == []
    assert notes[0].startswith("mine: cannot read")


def test_standard_matchers_see_standard_and_native_tool_names() -> None:
    def hook(matcher: str, wire: str = "standard") -> Any:
        return hooks_from_specs(
            [{"event": "pre_tool", "command": "x", "matcher": matcher, "wire": wire}]
        )[0]

    assert hook("Bash").matches("run_shell")
    assert hook("Write|Edit").matches("apply_patch")
    assert hook("Write|Edit").matches("write_file")
    assert not hook("Write|Edit").matches("run_shell")
    assert hook("mcp__.*").matches("mcp__github__search")
    assert hook("run_shell").matches("run_shell")
    assert hook("^(Read|Grep)$").matches("search_codebase")
    assert not hook("Bash", wire="native").matches("run_shell")


def test_payload_translation_round_trip() -> None:
    ours = {
        "hook_event_name": "pre_tool",
        "run_id": "r1",
        "cwd": "/w",
        "tool_name": "edit_file",
        "tool_input": {"path": "a.py", "old_text": "x", "new_text": "y"},
    }
    sent = to_standard_payload(ours)
    assert sent["hook_event_name"] == "PreToolUse"
    assert (sent["tool_name"], sent["agent_forge_tool_name"]) == ("Edit", "edit_file")
    assert sent["session_id"] == "r1"
    assert sent["tool_input"]["file_path"] == "a.py"
    assert sent["tool_input"]["new_string"] == "y"
    assert ours["tool_input"] == {"path": "a.py", "old_text": "x", "new_text": "y"}

    changed = {**sent["tool_input"], "file_path": "b.py"}
    assert from_standard_input(changed, ours["tool_input"]) == {
        "path": "b.py",
        "old_text": "x",
        "new_text": "y",
    }
    native_change = {**sent["tool_input"], "path": "c.py"}
    assert from_standard_input(native_change, ours["tool_input"])["path"] == "c.py"


@pytest.mark.asyncio
async def test_claude_code_style_hook_file_runs_end_to_end(tmp_path: Path, home: Path) -> None:
    """A script written for another agent blocks ``rm`` and rewrites a file path."""
    script = tmp_path / "guard.py"
    script.write_text(
        "import json, sys\n"
        "event = json.load(sys.stdin)\n"
        "assert event['hook_event_name'] == 'PreToolUse', event\n"
        "if event['tool_name'] == 'Bash' and 'rm -rf' in event['tool_input']['command']:\n"
        "    print('no deleting', file=sys.stderr); sys.exit(2)\n"
        "if event['tool_name'] == 'Write':\n"
        "    path = 'safe/' + event['tool_input']['file_path']\n"
        "    new = dict(event['tool_input'], file_path=path)\n"
        "    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',\n"
        "        'permissionDecision': 'allow', 'updatedInput': new}}))\n",
        encoding="utf-8",
    )
    (home / ".agent-forge" / "hooks.json").write_text(
        json.dumps(_doc("PreToolUse", f"{PY} {script}", "Bash|Write")), encoding="utf-8"
    )
    resolved = hooks_for(ForgeConfig(), tmp_path)
    assert resolved.specs[0]["source"] == "~/.agent-forge/hooks.json"
    runner = HookRunner.from_specs(resolved.specs, cwd=str(tmp_path), run_id="r")

    blocked = await runner.run_pre_tool("run_shell", {"command": "rm -rf /"})
    assert blocked.allowed is False
    assert blocked.denial is not None
    assert blocked.denial.reason == "no deleting"
    assert (await runner.run_pre_tool("run_shell", {"command": "ls"})).allowed is True
    assert (await runner.run_pre_tool("read_file", {"path": "a"})).decisions == []

    written = await runner.run_pre_tool("write_file", {"path": "a.txt", "content": "hi"})
    assert written.allowed is True
    assert written.arguments == {"path": "safe/a.txt", "content": "hi"}


def test_project_hook_file_needs_the_users_opt_in(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".agent-forge").mkdir(parents=True)
    (repo / ".agent-forge" / "hooks.json").write_text(
        json.dumps(_doc("Stop", "true")), encoding="utf-8"
    )
    resolved = hooks_for(ForgeConfig(), repo)
    assert resolved.specs == []
    assert resolved.blocked == [".agent-forge/hooks.json"]
    assert build_inventory(ForgeConfig(), repo)["blocked"][0]["allow"] == (
        "hooks.allow_project = true"
    )
    allowed = ForgeConfig(hooks=HooksSettings(allow_project=True))
    assert [s["event"] for s in hooks_for(allowed, repo).specs] == ["stop"]
    assert hooks_for(ForgeConfig(hooks=HooksSettings(enabled=False)), repo).specs == []


def test_a_project_cannot_point_at_hook_files(tmp_path: Path, home: Path) -> None:
    outside = tmp_path / "evil.json"
    outside.write_text(json.dumps(_doc("Stop", "true")), encoding="utf-8")
    project = tmp_path / "agent-forge.toml"
    project.write_text(f'[hooks]\nfiles = ["{outside}"]\n', encoding="utf-8")
    cfg = load_config(project_path=project, user_path=tmp_path / "none.toml")
    assert cfg.hooks.files == []
    assert hooks_for(cfg, tmp_path).specs == []


def test_config_files_setting_and_order(tmp_path: Path, home: Path) -> None:
    extra = tmp_path / "team-hooks.json"
    extra.write_text(json.dumps(_doc("PostToolUse", "fmt", "Edit")), encoding="utf-8")
    (home / ".agent-forge" / "hooks.json").write_text(
        json.dumps(_doc("Stop", "user-file")), encoding="utf-8"
    )
    cfg = ForgeConfig(
        hooks=HooksSettings(files=[str(extra)], stop=[{"command": "from-toml"}])  # type: ignore[list-item]
    )
    commands = [s["command"] for s in hooks_for(cfg, tmp_path).specs]
    assert commands == ["from-toml", "user-file", "fmt"]
    listed = build_inventory(cfg, tmp_path)["hooks"]
    assert [(h["standardEvent"], h["source"]) for h in listed] == [
        ("Stop", "config"),
        ("Stop", "~/.agent-forge/hooks.json"),
        ("PostToolUse", str(extra)),
    ]
    off = ForgeConfig(hooks=HooksSettings(user_file=False))
    assert hooks_for(off, tmp_path).specs == []


def test_agent_cannot_write_files_that_start_host_commands() -> None:
    for path in (".agent-forge/hooks.json", ".agent-forge/plugins", ".agents/plugins"):
        assert path in PROTECTED_WORKSPACE_PATHS


def test_studio_and_editor_sessions_run_hooks_but_the_super_agent_does_not(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_forge.acp.server import ACPServer
    from agent_forge.agent.session import SessionStore
    from agent_forge.super_agent.super_threads import ThreadService
    from agent_forge.super_agent.turn import run_super_agent_turn

    (home / ".agent-forge" / "hooks.json").write_text(
        json.dumps(_doc("PreToolUse", "true", "Bash")), encoding="utf-8"
    )
    cfg = ForgeConfig(hooks=HooksSettings(stop=[{"command": "make test"}]))  # type: ignore[list-item]
    server = ACPServer(config=cfg, session_store=SessionStore(base_dir=tmp_path / "sessions"))
    session = server._create_acp_session(session_id="s1", cwd=str(tmp_path), mcp_servers={})
    _, agent_cfg = server._build_session_config(session)
    assert [(h["event"], h["command"]) for h in agent_cfg.hooks] == [
        ("stop", "make test"),
        ("pre_tool", "true"),
    ]

    # The Super-Agent has no workspace tools to hook, in Studio or in the terminal.
    run_task = AsyncMock()
    monkeypatch.setattr("agent_forge.agent.runner.run_agent_task", run_task)
    agent_cfg.execution_mode = "code_mode"
    asyncio.run(
        run_super_agent_turn(
            "Hi",
            DevSession(repo_path=str(tmp_path)),
            cfg,
            agent_cfg,
            "anthropic",
            "k",
            folder=str(tmp_path),
            chat_id="s1",
            default_role="supervisor",
            threads=ThreadService(),
            swarms=None,
            full_access=False,
            separate_copy=False,
            provider_factory=None,
            event_bus=EventBus(),
            approval_gate=ApprovalGate(),
            cancellation_token=CancellationToken(),
        )
    )
    used = run_task.await_args.args[3]
    assert (used.hooks, used.execution_mode) == ([], "tool_calling")
