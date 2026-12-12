"""Plugin packages: skills, MCP servers and hooks shipped in one folder (#624).

:mod:`agent_forge.plugins.manifest` validates the files and
:mod:`agent_forge.plugins.loader` finds and loads the packages. The helpers
here resolve, for one run, everything the configuration and the plugins add.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent_forge.plugins.loader import PluginSet
    from agent_forge.skills.loader import SkillCatalog

#: A project's own hooks file in the cross-agent format; needs ``hooks.allow_project``.
PROJECT_HOOKS_FILE = ".agent-forge/hooks.json"
USER_HOOKS_FILE = ".agent-forge/hooks.json"


def plugins_for(cfg: Any, repo_path: Path | str | None = None) -> PluginSet:
    """Load the plugins *cfg* enables for *repo_path*; empty for a config without them."""
    from agent_forge.config import PluginsSettings
    from agent_forge.plugins.loader import PluginSet, discover_plugins

    raw = getattr(cfg, "plugins", None)
    if not isinstance(raw, PluginsSettings):
        return PluginSet()
    return discover_plugins(raw, repo_path)


def skills_for(cfg: Any, repo_path: Path | str | None = None) -> SkillCatalog | None:
    """Discover the skills for a run, plugins included; ``None`` when skills are off."""
    from agent_forge.config import SkillsSettings
    from agent_forge.skills.loader import discover_skills

    raw = getattr(cfg, "skills", None)
    settings = raw if isinstance(raw, SkillsSettings) else SkillsSettings()
    if not settings.enabled:
        return None
    return discover_skills(
        repo_path,
        include_project=settings.project,
        include_user=settings.user,
        extra_dirs=settings.extra_dirs,
        plugin_skills=plugins_for(cfg, repo_path).skills(),
    )


@dataclass
class ResolvedHooks:
    """Hook specs for one run, with what was skipped."""

    specs: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    """Project hook files not loaded because the user has not allowed them."""


def hooks_for(
    cfg: Any, repo_path: Path | str | None = None, *, profile: Any | None = None
) -> ResolvedHooks:
    """Collect hooks in run order: config, hook files, plugins, then the profile's."""
    from agent_forge.agent.hook_compat import load_hooks_file
    from agent_forge.config import HooksSettings

    out = ResolvedHooks()
    raw = getattr(cfg, "hooks", None)
    settings = raw if isinstance(raw, HooksSettings) else None
    if settings is not None and not settings.enabled:
        return out
    if settings is not None:
        out.specs.extend(settings.specs())
        files: list[tuple[Path, str]] = []
        if settings.user_file:
            files.append((Path.home() / USER_HOOKS_FILE, "~/" + USER_HOOKS_FILE))
        files.extend((Path(f).expanduser(), str(f)) for f in settings.files if str(f).strip())
        if repo_path is not None:
            project_file = Path(repo_path) / PROJECT_HOOKS_FILE
            if project_file.is_file():
                if settings.allow_project and project_file.resolve().is_relative_to(
                    Path(repo_path).resolve()
                ):
                    files.append((project_file, PROJECT_HOOKS_FILE))
                else:
                    out.blocked.append(PROJECT_HOOKS_FILE)
        for path, label in files:
            specs, notes = load_hooks_file(path, source=label)
            out.specs.extend(specs)
            out.notes.extend(notes)
        plugins = plugins_for(cfg, repo_path)
        out.specs.extend(plugins.hooks())
    profile_hooks = getattr(profile, "hooks", None)
    if isinstance(profile_hooks, list):
        out.specs.extend(dict(h) for h in profile_hooks if isinstance(h, dict))
    return out


__all__ = [
    "PROJECT_HOOKS_FILE",
    "USER_HOOKS_FILE",
    "ResolvedHooks",
    "hooks_for",
    "plugins_for",
    "skills_for",
]
