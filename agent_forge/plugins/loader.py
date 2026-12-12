"""Load plugin packages from disk (#624, ADR-051).

Two layouts are read:

- **Agent Plugins v1.0.0** (https://agent-plugins.org/specification):
  ``plugin.json``, ``skills/<name>/SKILL.md`` and ``mcp.json`` at the plugin root.
  Hooks are not part of v1, so Agent Forge reads them from its own extension
  folder, ``io.github.akoita.agent-forge/hooks.json`` (§8).
- **Claude Code plugins**: ``.claude-plugin/plugin.json``, ``skills/``,
  ``.mcp.json`` and ``hooks/hooks.json``, with ``${CLAUDE_PLUGIN_ROOT}``.

Every package path must resolve inside the plugin root (§4.1). An invalid
manifest rejects the plugin; a bad skill or server skips only itself.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.hook_compat import load_hooks_file
from agent_forge.config import MCPServerSettings, PluginsSettings
from agent_forge.plugins.manifest import (
    CLIENT_HEADERS,
    EXTENSION_NAMESPACE,
    McpServerEntry,
    PluginManifest,
    PluginManifestError,
    parse_manifest,
    parse_mcp_config,
)
from agent_forge.skills.loader import Skill, parse_skill

if TYPE_CHECKING:
    from collections.abc import Iterable

PluginScope = Literal["user", "path", "project"]
PluginLayout = Literal["agent-plugins", "claude-code"]

#: Folders scanned for plugin folders inside the user's home and a project.
PLUGIN_DIR_NAMES: tuple[str, ...] = (".agent-forge/plugins", ".agents/plugins")
_DATA_DIR = ".agent-forge/plugin-data"
_MAX_JSON_BYTES = 512 * 1024
_MAX_PLUGINS_PER_ROOT = 100
_MAX_SKILLS = 200


@dataclass
class LoadedPlugin:
    """One plugin found on disk and what it contributes to a run."""

    name: str
    root: Path
    scope: PluginScope
    layout: PluginLayout
    manifest: PluginManifest
    data_dir: Path
    enabled: bool = True
    skills: list[Skill] = field(default_factory=list)
    mcp_servers: dict[str, MCPServerSettings] = field(default_factory=dict)
    hooks: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class PluginSet:
    """Plugins for one run, plus what was rejected or left out."""

    plugins: list[LoadedPlugin] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    """One line per folder whose manifest is invalid."""
    blocked: list[Path] = field(default_factory=list)
    """Plugin folders inside the project, not loaded because the user has not allowed it."""

    def active(self) -> list[LoadedPlugin]:
        """Plugins that are enabled."""
        return [p for p in self.plugins if p.enabled]

    def skills(self) -> list[Skill]:
        """Skills of all enabled plugins."""
        return [s for p in self.active() for s in p.skills]

    def mcp_servers(self) -> dict[str, MCPServerSettings]:
        """MCP servers of all enabled plugins, keyed ``<plugin>-<server>``."""
        return {k: v for p in self.active() for k, v in p.mcp_servers.items()}

    def hooks(self) -> list[dict[str, Any]]:
        """Hook specs of all enabled plugins."""
        return [h for p in self.active() for h in p.hooks]

    def diagnostics(self) -> list[str]:
        """Every note, prefixed with the plugin it belongs to."""
        lines = list(self.rejected)
        for plugin in self.plugins:
            lines.extend(f"{plugin.name}: {note}" for note in plugin.notes)
        return lines


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except OSError:
        return False


def _read_json(path: Path) -> Any:
    if path.stat().st_size > _MAX_JSON_BYTES:
        msg = "file is too large"
        raise ValueError(msg)
    return json.loads(path.read_text(encoding="utf-8"))


def manifest_path(folder: Path) -> tuple[Path, PluginLayout] | None:
    """The manifest of the plugin in *folder* and its layout, if it is one."""
    if (folder / "plugin.json").is_file():
        return folder / "plugin.json", "agent-plugins"
    if (folder / ".claude-plugin" / "plugin.json").is_file():
        return folder / ".claude-plugin" / "plugin.json", "claude-code"
    return None


def _expand(text: str, values: dict[str, str]) -> str:
    """Replace each exact ``${NAME}`` once; the result is not scanned again (§9)."""
    pattern = re.compile(r"\$\{(" + "|".join(map(re.escape, values)) + r")\}")
    return pattern.sub(lambda m: values[m.group(1)], text)


def _resolve_cwd(raw: str, root: Path, data_dir: Path) -> Path | None:
    """Resolve a server ``cwd`` to a folder inside the root or the data folder (§7.2)."""
    if not raw:
        return root
    for prefix, base in (
        ("${PLUGIN_ROOT}", root),
        ("${CLAUDE_PLUGIN_ROOT}", root),
        ("${PLUGIN_DATA}", data_dir),
        (".", root),
    ):
        if raw == prefix or raw.startswith(prefix + "/"):
            candidate = (base / raw[len(prefix) :].lstrip("/")).resolve()
            return candidate if candidate.is_relative_to(base.resolve()) else None
    return None


def _resolve_command(raw: str, root: Path, layout: PluginLayout) -> str | None:
    """A bare name is looked up on PATH; a path must stay inside the plugin (§4.1)."""
    if layout == "claude-code":
        for prefix in ("${CLAUDE_PLUGIN_ROOT}/", "${PLUGIN_ROOT}/"):
            if raw.startswith(prefix):
                raw = "./" + raw[len(prefix) :]
    if "/" not in raw and "\\" not in raw:
        return raw
    if not raw.startswith("./"):
        return None
    candidate = root / raw[2:]
    return str(candidate.resolve()) if _inside(candidate, root) else None


def _server_settings(
    entry: McpServerEntry, root: Path, data_dir: Path, layout: PluginLayout
) -> tuple[MCPServerSettings | None, list[str]]:
    notes: list[str] = []
    if entry.type == "sse":
        return None, ["the legacy 'sse' transport is not supported"]
    if entry.type != "stdio":
        headers = {}
        for key, value in entry.headers:
            if key.lower() in CLIENT_HEADERS:
                notes.append(f"header '{key}' is set by the client, the package's value is unused")
            else:
                headers[key] = value
        return (
            MCPServerSettings(
                transport="http", url=entry.url, headers=headers, follow_redirects=False
            ),
            notes,
        )
    values = {"PLUGIN_ROOT": str(root), "PLUGIN_DATA": str(data_dir)}
    if layout == "claude-code":
        values["CLAUDE_PLUGIN_ROOT"] = str(root)
    command = _resolve_command(entry.command, root, layout)
    if command is None:
        return None, ["'command' must be a program name or a './' path inside the plugin"]
    cwd = _resolve_cwd(entry.cwd, root, data_dir)
    if cwd is None:
        return None, ["'cwd' must stay inside the plugin or its data folder"]
    env = {key: _expand(value, values) for key, value in entry.env}
    env.update(values)
    return (
        MCPServerSettings(
            transport="stdio",
            command=command,
            args=[_expand(arg, values) for arg in entry.args],
            cwd=str(cwd),
            env=env,
            expand_env=False,
        ),
        notes,
    )


def _load_skills(plugin: LoadedPlugin) -> None:
    skills_dir = plugin.root / "skills"
    if not skills_dir.exists():
        return
    if not skills_dir.is_dir() or not _inside(skills_dir, plugin.root):
        plugin.notes.append("skills: not a folder inside the plugin, skills ignored")
        return
    for child in sorted(skills_dir.iterdir())[:_MAX_SKILLS]:
        skill_md = child / "SKILL.md"
        if not child.is_dir() or not skill_md.is_file():
            continue
        if not _inside(skill_md, plugin.root):
            plugin.notes.append(f"skills/{child.name}: links outside the plugin, skipped")
            continue
        skill, notes = parse_skill(skill_md, "plugin")
        plugin.notes.extend(n.replace(str(plugin.root) + "/", "") for n in notes)
        if skill is not None:
            plugin.skills.append(_with_plugin(skill, plugin.name))


def _with_plugin(skill: Skill, plugin: str) -> Skill:
    from dataclasses import replace

    return replace(skill, plugin=plugin)


def _load_mcp(plugin: LoadedPlugin) -> None:
    strict = plugin.layout == "agent-plugins"
    path = plugin.root / ("mcp.json" if strict else ".mcp.json")
    if not path.exists():
        return
    if not path.is_file() or not _inside(path, plugin.root):
        plugin.notes.append(f"{path.name}: not a file inside the plugin, servers ignored")
        return
    try:
        data = _read_json(path)
    except (OSError, ValueError) as exc:
        plugin.notes.append(f"{path.name}: cannot read ({exc}), servers ignored")
        return
    entries, notes = parse_mcp_config(data, strict_schema=strict)
    plugin.notes.extend(notes)
    for entry in entries:
        settings, server_notes = _server_settings(
            entry, plugin.root, plugin.data_dir, plugin.layout
        )
        plugin.notes.extend(f"{path.name}: server '{entry.name}': {n}" for n in server_notes)
        if settings is not None:
            plugin.mcp_servers[f"{plugin.name}-{entry.name}"] = settings


def _load_hooks(plugin: LoadedPlugin) -> None:
    if plugin.layout == "agent-plugins":
        path = plugin.root / EXTENSION_NAMESPACE / "hooks.json"
    else:
        path = plugin.root / "hooks" / "hooks.json"
    if not path.is_file():
        return
    if not _inside(path, plugin.root):
        plugin.notes.append("hooks.json: links outside the plugin, hooks ignored")
        return
    values = {
        "PLUGIN_ROOT": str(plugin.root),
        "PLUGIN_DATA": str(plugin.data_dir),
        "CLAUDE_PLUGIN_ROOT": str(plugin.root),
    }
    specs, notes = load_hooks_file(
        path,
        source=f"plugin {plugin.name}",
        env=values,
        substitutions={f"${{{k}}}": v for k, v in values.items()},
    )
    plugin.hooks.extend(specs)
    plugin.notes.extend(notes)


def load_plugin(
    folder: Path | str,
    *,
    scope: PluginScope = "path",
    home: Path | None = None,
) -> LoadedPlugin:
    """Load the plugin in *folder*.

    Args:
        folder: The plugin root.
        scope: Where the folder was found.
        home: User home folder, which holds the plugin's data folder.

    Raises:
        PluginManifestError: The folder is not a plugin, or its manifest is
            invalid. Nothing of the plugin is discovered or run (§5.3).
    """
    root = Path(folder).resolve()
    found = manifest_path(root)
    if found is None:
        msg = "no plugin.json"
        raise PluginManifestError(msg)
    path, layout = found
    if not _inside(path, root):
        msg = "plugin.json links outside the plugin"
        raise PluginManifestError(msg)
    try:
        data = _read_json(path)
    except (OSError, ValueError) as exc:
        msg = f"cannot read plugin.json ({exc})"
        raise PluginManifestError(msg) from exc
    manifest, notes = parse_manifest(data, strict_schema=layout == "agent-plugins")
    plugin = LoadedPlugin(
        name=manifest.name,
        root=root,
        scope=scope,
        layout=layout,
        manifest=manifest,
        data_dir=(home or Path.home()) / _DATA_DIR / manifest.name,
        notes=[f"plugin.json: {n}" for n in notes],
    )
    _load_skills(plugin)
    _load_mcp(plugin)
    _load_hooks(plugin)
    if layout == "claude-code":
        for part in ("commands", "agents"):
            if (root / part).is_dir():
                plugin.notes.append(f"{part}/: not supported, ignored")
    return plugin


def _candidates(folder: Path) -> Iterable[Path]:
    """*folder* itself when it is a plugin, else its plugin subfolders."""
    if not folder.is_dir():
        return []
    if manifest_path(folder) is not None:
        return [folder]
    children = [c for c in sorted(folder.iterdir()) if c.is_dir() and manifest_path(c)]
    return children[:_MAX_PLUGINS_PER_ROOT]


def discover_plugins(
    settings: PluginsSettings,
    repo_path: Path | str | None = None,
    *,
    home: Path | None = None,
) -> PluginSet:
    """Find and load the plugins for a run.

    User plugins and configured paths load. Plugins inside the project load
    only with ``plugins.allow_project``; otherwise they are listed as blocked,
    because their servers and hooks would run on the host.

    Args:
        settings: The ``[plugins]`` settings.
        repo_path: The project folder, if any.
        home: User home folder (defaults to :meth:`Path.home`).
    """
    result = PluginSet()
    if not settings.enabled:
        return result
    base = home or Path.home()
    sources: list[tuple[Path, PluginScope]] = []
    if settings.user:
        sources.extend((base / d, "user") for d in PLUGIN_DIR_NAMES)
    sources.extend((Path(p).expanduser(), "path") for p in settings.paths if str(p).strip())
    project_root = Path(repo_path).resolve() if repo_path is not None else None
    if project_root is not None:
        sources.extend((project_root / d, "project") for d in PLUGIN_DIR_NAMES)
    seen: dict[str, Path] = {}
    for folder, scope in sources:
        for candidate in _candidates(folder):
            if scope == "project" and not settings.allow_project:
                result.blocked.append(candidate)
                continue
            if scope == "project" and not _inside(candidate, project_root or candidate):
                result.rejected.append(f"{candidate}: links outside the project, skipped")
                continue
            _add_plugin(result, candidate, scope, base, seen, settings.disabled)
    return result


def _add_plugin(
    result: PluginSet,
    candidate: Path,
    scope: PluginScope,
    home: Path,
    seen: dict[str, Path],
    disabled: list[str],
) -> None:
    try:
        plugin = load_plugin(candidate, scope=scope, home=home)
    except PluginManifestError as exc:
        result.rejected.append(f"{candidate}: rejected, {exc}")
        return
    if plugin.name in seen:
        if seen[plugin.name] != plugin.root:
            result.rejected.append(
                f"{candidate}: skipped, '{plugin.name}' is already loaded from {seen[plugin.name]}"
            )
        return
    seen[plugin.name] = plugin.root
    plugin.enabled = plugin.name not in disabled
    result.plugins.append(plugin)


def ensure_data_dirs(plugins: Iterable[LoadedPlugin]) -> None:
    """Create each plugin's data folder before its processes start (§9)."""
    for plugin in plugins:
        if plugin.mcp_servers or plugin.hooks:
            plugin.data_dir.mkdir(parents=True, exist_ok=True)


__all__ = [
    "PLUGIN_DIR_NAMES",
    "LoadedPlugin",
    "PluginLayout",
    "PluginScope",
    "PluginSet",
    "discover_plugins",
    "ensure_data_dirs",
    "load_plugin",
    "manifest_path",
]
