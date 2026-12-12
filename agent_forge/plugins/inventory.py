"""One listing of the skills, plugins and hooks a folder gets (#623-#626).

The command line and Studio show the same data, so both read it from here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_forge.agent.hook_compat import STANDARD_EVENT_NAMES
from agent_forge.plugins import hooks_for, plugins_for, skills_for


def _short(path: Path | str, repo_path: Path | str | None) -> str:
    """A path as the user would write it: relative to the project or to ``~``."""
    text = Path(path)
    for base, prefix in ((repo_path, ""), (Path.home(), "~/")):
        if base is None:
            continue
        try:
            return prefix + text.resolve().relative_to(Path(base).resolve()).as_posix()
        except (ValueError, OSError):
            continue
    return str(path)


def build_inventory(cfg: Any, repo_path: Path | str | None = None) -> dict[str, Any]:
    """List what *cfg* loads for *repo_path*.

    Returns:
        ``skills``, ``plugins`` and ``hooks`` lists, ``blocked`` (project items
        left out until the user allows them) and ``warnings``.
    """
    plugins = plugins_for(cfg, repo_path)
    catalog = skills_for(cfg, repo_path)
    hooks = hooks_for(cfg, repo_path)
    warnings = [*plugins.diagnostics(), *hooks.notes]
    skills: list[dict[str, Any]] = []
    if catalog is not None:
        warnings.extend(catalog.diagnostics)
        for skill in sorted(catalog.skills.values(), key=lambda s: s.name):
            skills.append(
                {
                    "name": skill.name,
                    "description": skill.description,
                    "scope": skill.scope,
                    "plugin": skill.plugin,
                    "location": _short(skill.location, repo_path),
                    "modelInvocable": skill.model_invocable,
                    "license": skill.license,
                    "compatibility": skill.compatibility,
                }
            )
    blocked = [
        {
            "kind": "plugin",
            "path": _short(path, repo_path),
            "allow": "plugins.allow_project = true",
        }
        for path in plugins.blocked
    ]
    blocked.extend(
        {"kind": "hooks", "path": path, "allow": "hooks.allow_project = true"}
        for path in hooks.blocked
    )
    return {
        "skills": skills,
        "plugins": [
            {
                "name": p.name,
                "version": p.manifest.version,
                "description": p.manifest.description,
                "scope": p.scope,
                "format": p.layout,
                "enabled": p.enabled,
                "location": _short(p.root, repo_path),
                "skills": [s.name for s in p.skills],
                "mcpServers": sorted(p.mcp_servers),
                "hooks": len(p.hooks),
                "notes": list(p.notes),
            }
            for p in plugins.plugins
        ],
        "hooks": [
            {
                "event": spec["event"],
                "standardEvent": STANDARD_EVENT_NAMES.get(spec["event"], spec["event"]),
                "matcher": spec.get("matcher") or "",
                "command": spec.get("command") or spec.get("entry_point") or "",
                "name": spec.get("name") or "",
                "source": spec.get("source") or "config",
            }
            for spec in hooks.specs
        ],
        "blocked": blocked,
        "warnings": list(dict.fromkeys(warnings)),
    }


__all__ = ["build_inventory"]
