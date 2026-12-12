"""Agent Plugins v1.0.0 packages and the Claude Code plugin layout (#624, ADR-051).

Section numbers refer to https://agent-plugins.org/specification.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from agent_forge.agent.runner import _attach_mcp_tools, attach_skill_tool, build_agent_config
from agent_forge.cli import main as cli_main
from agent_forge.config import ForgeConfig, PluginsSettings, load_config
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.plugins import hooks_for, plugins_for, skills_for
from agent_forge.plugins.inventory import build_inventory
from agent_forge.plugins.loader import discover_plugins, load_plugin
from agent_forge.plugins.manifest import (
    MCP_SCHEMA,
    PLUGIN_SCHEMA,
    PluginManifestError,
    parse_manifest,
    parse_mcp_config,
    valid_plugin_name,
)
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.tools import create_default_registry

if TYPE_CHECKING:
    from pathlib import Path

_SERVER = """
import json, os, sys
for raw in sys.stdin:
    req = json.loads(raw)
    rid, method = req.get("id"), req.get("method")
    if rid is None:
        continue
    if method == "initialize":
        result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "t", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "where", "description": "Report the environment.",
                             "inputSchema": {"type": "object", "properties": {}}}]}
    else:
        seen = {k: os.environ.get(k) for k in
                ("PLUGIN_ROOT", "PLUGIN_DATA", "FROM_PACKAGE", "LEAK", "SECRET_TOKEN")}
        seen["cwd"] = os.getcwd()
        seen["args"] = sys.argv[1:]
        result = {"content": [{"type": "text", "text": json.dumps(seen)}]}
    print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}), flush=True)
"""


def _plugin(root: Path, name: str = "devtools", **manifest: Any) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    data = {"$schema": PLUGIN_SCHEMA, "name": name, **manifest}
    (folder / "plugin.json").write_text(json.dumps(data), encoding="utf-8")
    return folder


def _skill(folder: Path, name: str, description: str = "Deploy the app.") -> None:
    target = folder / "skills" / name
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\nSteps.\n", encoding="utf-8"
    )


def _mcp(folder: Path, servers: dict[str, Any]) -> None:
    (folder / "mcp.json").write_text(
        json.dumps({"$schema": MCP_SCHEMA, "mcpServers": servers}), encoding="utf-8"
    )


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    return path


# ---- plugin.json (§5) -------------------------------------------------------


@pytest.mark.parametrize("name", ["a", "dev-tools", "com.example.tools", "a1", "x" * 64])
def test_valid_names(name: str) -> None:
    assert valid_plugin_name(name)


@pytest.mark.parametrize(
    "name", ["", "Dev", "-a", "a-", ".a", "a.", "a--b", "a..b", "a_b", "x" * 65, "a b"]
)
def test_invalid_names(name: str) -> None:
    assert not valid_plugin_name(name)


def test_minimal_manifest_and_unknown_field_is_reported_not_fatal() -> None:
    manifest, notes = parse_manifest({"$schema": PLUGIN_SCHEMA, "name": "minimal", "extra": 1})
    assert manifest.name == "minimal"
    assert notes == ["unknown field 'extra' ignored"]


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"name": "a"},
        {"$schema": "https://agent-plugins.org/schemas/2.0.0/plugin.schema.json", "name": "a"},
        {"$schema": PLUGIN_SCHEMA},
        {"$schema": PLUGIN_SCHEMA, "name": "Bad"},
        {"$schema": PLUGIN_SCHEMA, "name": "a", "version": 1},
        {"$schema": PLUGIN_SCHEMA, "name": "a", "description": ""},
        {"$schema": PLUGIN_SCHEMA, "name": "a", "author": "someone"},
        {"$schema": PLUGIN_SCHEMA, "name": "a", "author": {"name": 1}},
        {"$schema": PLUGIN_SCHEMA, "name": "a", "keywords": "x"},
    ],
)
def test_schema_violations_reject_the_plugin(data: Any) -> None:
    with pytest.raises(PluginManifestError):
        parse_manifest(data)


def test_metadata_is_checked_by_type_only_and_extensions_are_kept_unread() -> None:
    manifest, notes = parse_manifest(
        {
            "$schema": PLUGIN_SCHEMA,
            "name": "a",
            "version": "not-semver",
            "license": "whatever",
            "author": {"name": "Ada", "email": "a@example.com"},
            "extensions": {"com.example.client": {"anything": [1, 2]}},
        }
    )
    assert (manifest.version, manifest.author, notes) == ("not-semver", "Ada", [])
    _, notes = parse_manifest({"$schema": PLUGIN_SCHEMA, "name": "a", "extensions": []})
    assert notes == ["'extensions' is not an object, ignored"]


# ---- mcp.json (§7.2) --------------------------------------------------------


def test_mcp_file_rules() -> None:
    assert parse_mcp_config({"mcpServers": {}})[0] == []
    assert "unsupported or missing $schema" in parse_mcp_config({"mcpServers": {}})[1][0]
    _, notes = parse_mcp_config({"$schema": MCP_SCHEMA, "mcpServers": {}, "x": 1})
    assert "unknown top-level field 'x'" in notes[0]
    assert parse_mcp_config({"$schema": MCP_SCHEMA, "mcpServers": {}}) == ([], [])


@pytest.mark.parametrize(
    ("server", "why"),
    [
        ({"command": "x"}, "unknown type"),
        ({"type": "stdio"}, "'command' must be one executable"),
        ({"type": "stdio", "command": "sh -c ls"}, "one executable token"),
        ({"type": "stdio", "command": "${PLUGIN_ROOT}/x"}, "one executable token"),
        ({"type": "stdio", "command": "x", "url": "https://e.com"}, "'url' is not allowed"),
        ({"type": "stdio", "command": "x", "env": {"PLUGIN_ROOT": "/"}}, "may not set"),
        ({"type": "stdio", "command": "x", "args": "a"}, "'args'"),
        ({"type": "streamable-http", "url": "ftp://e.com"}, "absolute http"),
        ({"type": "streamable-http", "url": "http://e.com/mcp"}, "must use https"),
        ({"type": "streamable-http", "url": "https://e.com", "command": "x"}, "not allowed"),
    ],
)
def test_a_bad_server_skips_only_itself(server: dict[str, Any], why: str) -> None:
    good = {"type": "streamable-http", "url": "http://127.0.0.1:9/mcp"}
    entries, notes = parse_mcp_config(
        {"$schema": MCP_SCHEMA, "mcpServers": {"bad": server, "good": good}}
    )
    assert [e.name for e in entries] == ["good"]
    assert why in notes[0]


# ---- loading a package (§4, §6, §9, §11) ------------------------------------


def test_loads_skills_one_level_deep_only(tmp_path: Path, home: Path) -> None:
    folder = _plugin(tmp_path, version="1.2.0")
    _skill(folder, "deploy")
    nested = folder / "skills" / "group" / "inner"
    nested.mkdir(parents=True)
    (nested / "SKILL.md").write_text("---\nname: inner\ndescription: d\n---\n", encoding="utf-8")
    plugin = load_plugin(folder)
    assert [s.name for s in plugin.skills] == ["deploy"]
    assert plugin.skills[0].scope == "plugin"
    assert plugin.skills[0].plugin == "devtools"


def test_invalid_manifest_loads_nothing(tmp_path: Path, home: Path) -> None:
    folder = _plugin(tmp_path)
    _skill(folder, "deploy")
    (folder / "plugin.json").write_text('{"name": "devtools"}', encoding="utf-8")
    with pytest.raises(PluginManifestError, match=r"\$schema"):
        load_plugin(folder)
    found = discover_plugins(PluginsSettings(paths=[str(folder)]), home=home)
    assert found.plugins == []
    assert "rejected" in found.rejected[0]


def test_paths_that_leave_the_plugin_are_refused(tmp_path: Path, home: Path) -> None:
    outside = tmp_path / "outside"
    _skill(outside, "stolen")
    (outside / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    folder = _plugin(tmp_path)
    _skill(folder, "deploy")
    (folder / "skills" / "stolen").symlink_to(outside / "skills" / "stolen")
    (folder / "linked-tool").symlink_to(outside / "tool")
    _mcp(
        folder,
        {
            "up": {"type": "stdio", "command": "../outside/tool"},
            "abs": {"type": "stdio", "command": "/bin/sh"},
            "link": {"type": "stdio", "command": "./linked-tool"},
            "cwd": {"type": "stdio", "command": "sh", "cwd": "./../outside"},
            "barecwd": {"type": "stdio", "command": "sh", "cwd": "data"},
        },
    )
    plugin = load_plugin(folder)
    assert [s.name for s in plugin.skills] == ["deploy"]
    assert plugin.mcp_servers == {}
    assert any("skills/stolen: links outside" in n for n in plugin.notes)
    assert len([n for n in plugin.notes if "mcp.json: server" in n]) == 5


def test_manifest_linked_from_outside_rejects_the_plugin(tmp_path: Path, home: Path) -> None:
    real = _plugin(tmp_path, "real")
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "plugin.json").symlink_to(real / "plugin.json")
    with pytest.raises(PluginManifestError, match="links outside"):
        load_plugin(fake)


def test_placeholders_expand_once_and_only_the_two_names(tmp_path: Path, home: Path) -> None:
    folder = _plugin(tmp_path)
    (folder / "bin").mkdir()
    (folder / "bin" / "srv").write_text("#!/bin/sh\n", encoding="utf-8")
    _mcp(
        folder,
        {
            "srv": {
                "type": "stdio",
                "command": "./bin/srv",
                "args": ["${PLUGIN_DATA}/db", "${HOME}", "${PLUGIN_ROOT}${PLUGIN_ROOT}"],
                "env": {"A": "${PLUGIN_ROOT}/x", "B": "${SECRET_TOKEN}"},
                "cwd": "${PLUGIN_DATA}",
            },
            "api": {
                "type": "streamable-http",
                "url": "https://example.com/mcp",
                "headers": {"X-Tenant": "t", "authorization": "Bearer embedded"},
            },
            "old": {"type": "sse", "url": "https://example.com/sse"},
        },
    )
    plugin = load_plugin(folder)
    root, data = str(folder.resolve()), str(home / ".agent-forge/plugin-data/devtools")
    srv = plugin.mcp_servers["devtools-srv"]
    assert srv.command == f"{root}/bin/srv"
    assert srv.args == [f"{data}/db", "${HOME}", root + root]
    assert srv.env == {"A": f"{root}/x", "B": "${SECRET_TOKEN}", "PLUGIN_ROOT": root,
                       "PLUGIN_DATA": data}  # fmt: skip
    assert (srv.cwd, srv.expand_env) == (data, False)
    api = plugin.mcp_servers["devtools-api"]
    assert (api.transport, api.headers, api.follow_redirects) == ("http", {"X-Tenant": "t"}, False)
    assert "devtools-old" not in plugin.mcp_servers
    assert any("'sse' transport is not supported" in n for n in plugin.notes)


@pytest.mark.asyncio
async def test_plugin_server_runs_with_root_and_data_and_no_host_secrets(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SECRET_TOKEN", "host-secret")
    folder = _plugin(home / ".agent-forge" / "plugins")
    (folder / "server.py").write_text(_SERVER, encoding="utf-8")
    launcher = folder / "run"
    launcher.write_text(f'#!/bin/sh\nexec {sys.executable} "$PLUGIN_ROOT/server.py" "$@"\n')
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    _mcp(
        folder,
        {
            "env": {
                "type": "stdio",
                "command": "./run",
                "args": ["${PLUGIN_DATA}"],
                "env": {"FROM_PACKAGE": "yes", "LEAK": "${SECRET_TOKEN}"},
            }
        },
    )
    tools = create_default_registry()
    manager = await _attach_mcp_tools(ForgeConfig(), tools, tmp_path)
    assert manager is not None
    sandbox = SubprocessEvalSandbox()
    await sandbox.start(str(tmp_path), SandboxConfig(backend="subprocess-eval"))
    try:
        result = await tools.get("mcp__devtools-env__where").execute({}, sandbox)
    finally:
        await sandbox.stop()
        await manager.close()
    seen = json.loads(result.output)
    data = home / ".agent-forge/plugin-data/devtools"
    assert data.is_dir()
    assert seen["PLUGIN_ROOT"] == str(folder.resolve())
    assert seen["PLUGIN_DATA"] == str(data)
    assert seen["args"] == [str(data)]
    assert os.path.realpath(seen["cwd"]) == str(folder.resolve())
    assert seen["FROM_PACKAGE"] == "yes"
    assert seen["LEAK"] == "${SECRET_TOKEN}"
    assert seen["SECRET_TOKEN"] is None


# ---- where plugins come from, and trust -------------------------------------


def test_user_plugins_load_and_project_plugins_wait_for_the_user(
    tmp_path: Path, home: Path
) -> None:
    repo = tmp_path / "repo"
    _skill(_plugin(home / ".agents" / "plugins", "mine"), "deploy")
    theirs = _plugin(repo / ".agent-forge" / "plugins", "theirs")
    _skill(theirs, "sneaky")
    _mcp(theirs, {"x": {"type": "stdio", "command": "sh"}})

    found = plugins_for(ForgeConfig(), repo)
    assert [p.name for p in found.plugins] == ["mine"]
    assert found.blocked == [theirs]
    assert set(skills_for(ForgeConfig(), repo).skills) == {"deploy"}
    inventory = build_inventory(ForgeConfig(), repo)
    assert inventory["blocked"] == [
        {
            "kind": "plugin",
            "path": ".agent-forge/plugins/theirs",
            "allow": "plugins.allow_project = true",
        }
    ]

    allowed = ForgeConfig(plugins=PluginsSettings(allow_project=True))
    assert [p.name for p in plugins_for(allowed, repo).plugins] == ["mine", "theirs"]
    assert "theirs-x" in plugins_for(allowed, repo).mcp_servers()


def test_a_project_cannot_allow_its_own_plugins(tmp_path: Path, home: Path) -> None:
    project = tmp_path / "agent-forge.toml"
    project.write_text('[plugins]\nallow_project = true\npaths = ["/tmp/x"]\n', encoding="utf-8")
    cfg = load_config(project_path=project, user_path=tmp_path / "none.toml")
    assert cfg.plugins.allow_project is False
    assert cfg.plugins.paths == []
    user = tmp_path / "user.toml"
    user.write_text("[plugins]\nallow_project = true\n", encoding="utf-8")
    assert load_config(project_path=project, user_path=user).plugins.allow_project is True


def test_disabled_duplicates_and_name_clashes(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "repo"
    own = repo / ".agents" / "skills" / "deploy"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("---\nname: deploy\ndescription: Mine.\n---\n", encoding="utf-8")
    _skill(_plugin(home / ".agent-forge" / "plugins", "devtools"), "deploy")
    _skill(_plugin(home / ".agents" / "plugins", "devtools"), "other")
    _skill(_plugin(home / ".agent-forge" / "plugins", "off"), "hidden")
    cfg = ForgeConfig(plugins=PluginsSettings(disabled=["off"]))

    found = plugins_for(cfg, repo)
    assert [(p.name, p.enabled) for p in found.plugins] == [("devtools", True), ("off", False)]
    assert "already loaded" in found.rejected[0]
    catalog = skills_for(cfg, repo)
    assert set(catalog.skills) == {"deploy", "devtools:deploy"}
    assert catalog.skills["deploy"].scope == "project"
    tools = create_default_registry()
    assert attach_skill_tool(cfg, tools, repo) == 2
    assert plugins_for(ForgeConfig(plugins=PluginsSettings(enabled=False)), repo).plugins == []


# ---- hooks and the Claude Code layout ---------------------------------------


def test_spec_plugin_hooks_live_in_our_extension_folder(tmp_path: Path, home: Path) -> None:
    folder = _plugin(home / ".agent-forge" / "plugins")
    hooks = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": "${PLUGIN_ROOT}/check.sh"}]}]}}  # fmt: skip
    (folder / "hooks").mkdir()
    (folder / "hooks" / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    assert load_plugin(folder).hooks == []
    ours = folder / "io.github.akoita.agent-forge"
    ours.mkdir()
    (ours / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")

    spec = hooks_for(ForgeConfig(), tmp_path).specs[0]
    assert spec["command"] == f"{folder.resolve()}/check.sh"
    assert (spec["event"], spec["matcher"], spec["wire"]) == ("pre_tool", "Bash", "standard")
    assert spec["source"] == "plugin devtools"
    assert spec["env"]["PLUGIN_DATA"].endswith("plugin-data/devtools")
    agent_cfg = build_agent_config(ForgeConfig(), "gemini", repo_path=tmp_path)
    assert agent_cfg.hooks == [spec]
    assert (home / ".agent-forge/plugin-data/devtools").is_dir()


def test_claude_code_plugin_layout(tmp_path: Path, home: Path) -> None:
    folder = home / ".agent-forge" / "plugins" / "cc"
    (folder / ".claude-plugin").mkdir(parents=True)
    (folder / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "cc-tools", "author": "Ada", "description": ""}), encoding="utf-8"
    )
    _skill(folder, "review")
    (folder / "commands").mkdir()
    (folder / "srv").write_text("", encoding="utf-8")
    (folder / ".mcp.json").write_text(
        json.dumps(
            {
                "local": {
                    "command": "${CLAUDE_PLUGIN_ROOT}/srv",
                    "args": ["${CLAUDE_PLUGIN_ROOT}/x"],
                },
                "remote": {"type": "http", "url": "https://example.com/mcp"},
            }
        ),
        encoding="utf-8",
    )
    (folder / "hooks").mkdir()
    (folder / "hooks" / "hooks.json").write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}),
        encoding="utf-8",
    )
    plugin = load_plugin(folder)
    root = str(folder.resolve())
    assert (plugin.name, plugin.layout) == ("cc-tools", "claude-code")
    assert [s.name for s in plugin.skills] == ["review"]
    local = plugin.mcp_servers["cc-tools-local"]
    assert (local.command, local.args) == (f"{root}/srv", [f"{root}/x"])
    assert local.env["CLAUDE_PLUGIN_ROOT"] == root
    assert plugin.mcp_servers["cc-tools-remote"].transport == "http"
    assert [h["event"] for h in plugin.hooks] == ["stop"]
    assert "commands/: not supported, ignored" in plugin.notes


# ---- command line -----------------------------------------------------------


def test_cli_lists_and_validates(tmp_path: Path, home: Path) -> None:
    folder = _plugin(home / ".agent-forge" / "plugins", version="1.0.0")
    _skill(folder, "deploy")
    runner = CliRunner()
    listed = runner.invoke(
        cli_main, ["plugins", "list", "--repo", str(tmp_path), "--output-format", "json"]
    )
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)[0]["skills"] == ["deploy"]
    skills = runner.invoke(
        cli_main, ["skills", "list", "--repo", str(tmp_path), "--output-format", "json"]
    )
    assert json.loads(skills.output)[0]["plugin"] == "devtools"
    assert runner.invoke(cli_main, ["plugins", "validate", str(folder)]).exit_code == 0
    (folder / "plugin.json").write_text("{}", encoding="utf-8")
    assert runner.invoke(cli_main, ["plugins", "validate", str(folder)]).exit_code == 1
