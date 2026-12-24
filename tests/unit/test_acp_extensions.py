"""Skills as slash commands and the extensions listing for Studio (#626)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from starlette.testclient import TestClient

from agent_forge.acp.protocol import ACP_AVAILABLE_COMMANDS, build_available_commands_update
from agent_forge.acp.server import ACPServer
from agent_forge.acp.session_skills import expand_skill_command, skill_commands
from agent_forge.agent.session import SessionStore
from agent_forge.config import ForgeConfig
from agent_forge.super_agent.supervisor import SUPERVISOR_ROLE
from tests.unit.test_acp_ws_transport import _auth_headers, _make_app

if TYPE_CHECKING:
    from pathlib import Path

BODY = "STEP-ONE-MARKER"


def _skill(
    root: Path, name: str, description: str = "Write release notes.", extra: str = ""
) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n{extra}---\n{BODY}\n", encoding="utf-8"
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    folder = tmp_path / "repo"
    folder.mkdir()
    return folder


def test_skills_are_offered_as_commands_after_the_built_in_ones(repo: Path) -> None:
    _skill(repo / ".agents/skills", "release-notes", "d" * 400)
    _skill(repo / ".agents/skills", "manual", extra="disable-model-invocation: true\n")
    _skill(repo / ".agents/skills", "diff")  # a built-in command keeps its name
    commands = skill_commands(ForgeConfig(), repo)
    assert [c["name"] for c in commands] == ["manual", "release-notes"]
    assert len(commands[1]["description"]) == 160
    assert commands[0]["_meta"] == {"agentForge": {"kind": "skill", "scope": "project"}}
    update = build_available_commands_update("s1", commands)["update"]
    names = [c["name"] for c in update["availableCommands"]]
    assert names == [c["name"] for c in ACP_AVAILABLE_COMMANDS] + ["manual", "release-notes"]
    assert skill_commands(ForgeConfig(), None) == []


@pytest.mark.asyncio
async def test_a_slash_skill_prompt_loads_the_skill_for_the_turn(repo: Path) -> None:
    _skill(repo / ".agents/skills", "release-notes")
    cfg = ForgeConfig()
    task = await expand_skill_command(cfg, repo, "/release-notes for v1.2\nsince Monday")
    assert task is not None
    assert BODY in task
    assert task.endswith("Follow the skill above for this request:\nfor v1.2\nsince Monday")
    bare = await expand_skill_command(cfg, repo, "/release-notes")
    assert bare is not None
    assert bare.endswith("Apply the release-notes skill to this project.")
    assert await expand_skill_command(cfg, repo, "/unknown thing") is None
    assert await expand_skill_command(cfg, repo, "explain /release-notes") is None
    assert await expand_skill_command(cfg, repo, "/release-notesX") is None


@pytest.mark.asyncio
async def test_the_session_expands_the_command_but_not_for_the_supervisor(
    repo: Path, tmp_path: Path
) -> None:
    _skill(repo / ".agents/skills", "release-notes")
    server = ACPServer(
        config=ForgeConfig(), session_store=SessionStore(base_dir=tmp_path / "sessions")
    )
    session = server._create_acp_session(session_id="s1", cwd=str(repo), mcp_servers={})
    assert BODY in await server._plan_turn_task(session, "/release-notes now")
    assert await server._plan_turn_task(session, "plain prompt") == "plain prompt"
    session.role = SUPERVISOR_ROLE
    assert await server._plan_turn_task(session, "/release-notes now") == "/release-notes now"


def test_extensions_route_lists_skills_plugins_hooks_and_blocked_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)
    app, repo = _make_app(tmp_path)
    _skill(repo / ".agents/skills", "release-notes")
    plugin = home / ".agent-forge" / "plugins" / "devtools"
    _skill(plugin / "skills", "deploy", "Deploy the app.")
    (plugin / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "devtools",
                "version": "1.0.0",
            }
        ),
        encoding="utf-8",
    )
    (home / ".agent-forge" / "hooks.json").write_text(
        json.dumps(
            {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"command": "check"}]}]}}
        ),
        encoding="utf-8",
    )
    (repo / ".agent-forge").mkdir()
    (repo / ".agent-forge" / "hooks.json").write_text('{"hooks": {}}', encoding="utf-8")

    client = TestClient(app)
    assert client.get("/workspace/extensions").status_code == 401
    data = client.get("/workspace/extensions", headers=_auth_headers()).json()
    assert [(s["name"], s["scope"], s["plugin"]) for s in data["skills"]] == [
        ("deploy", "plugin", "devtools"),
        ("release-notes", "project", ""),
    ]
    assert data["skills"][1]["location"] == ".agents/skills/release-notes/SKILL.md"
    assert [(p["name"], p["skills"], p["format"]) for p in data["plugins"]] == [
        ("devtools", ["deploy"], "agent-plugins")
    ]
    assert data["plugins"][0]["location"] == "~/.agent-forge/plugins/devtools"
    assert data["hooks"] == [
        {
            "event": "pre_tool",
            "standardEvent": "PreToolUse",
            "matcher": "Bash",
            "command": "check",
            "name": "",
            "source": "~/.agent-forge/hooks.json",
        }
    ]
    assert data["blocked"] == [
        {"kind": "hooks", "path": ".agent-forge/hooks.json", "allow": "hooks.allow_project = true"}
    ]
