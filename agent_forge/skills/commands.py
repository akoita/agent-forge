"""Skills a user calls by name: ``/<skill> request``.

Terminal chat, Studio and editors over ACP share this module, so a skill
command means the same thing wherever it is typed. Each interface only decides
how to list the skills and which of its own commands keep their name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Container
    from pathlib import Path

    from agent_forge.skills.loader import Skill, SkillCatalog

_MAX_COMMANDS = 100


class SkillLoadError(RuntimeError):
    """A skill the user called could not be loaded."""


def callable_skills(
    cfg: Any, cwd: str | Path | None, *, reserved: Container[str] = ()
) -> tuple[SkillCatalog | None, list[Skill]]:
    """The folder's skills that work as a command, by name.

    Args:
        cfg: The resolved configuration.
        cwd: The session's folder; without one there are no skills.
        reserved: The interface's own command names, which a skill never takes over.

    Returns:
        The whole catalog, or ``None`` when skills are off, and the callable skills.
    """
    from agent_forge.plugins import skills_for

    catalog = skills_for(cfg, cwd) if cwd else None
    if catalog is None:
        return None, []
    skills = sorted(catalog.skills.values(), key=lambda s: s.name)
    offered = [s for s in skills if s.name not in reserved and " " not in s.name]
    return catalog, offered[:_MAX_COMMANDS]


async def skill_task(
    catalog: SkillCatalog, skill: Skill, cwd: str | Path | None, request: str
) -> str:
    """The turn's task for *skill*: its instructions, then the user's request.

    Raises:
        SkillLoadError: The skill's instructions could not be read.
    """
    from agent_forge.tools.activate_skill import ActivateSkillTool

    loaded = await ActivateSkillTool(catalog, cwd).render_activation(skill, None)
    if loaded.error:
        raise SkillLoadError(loaded.error)
    request = request.strip() or f"Apply the {skill.name} skill to this project."
    return f"{loaded.output}\n\nFollow the skill above for this request:\n{request}"


async def expand_skill_command(
    cfg: Any, cwd: str | Path | None, prompt: str, *, reserved: Container[str] = ()
) -> str | None:
    """The turn's task when *prompt* starts with ``/<skill>``, else ``None``."""
    stripped = prompt.strip()
    if not stripped.startswith("/"):
        return None
    head, _, rest = stripped[1:].partition(" ")
    name = head.split("\n", 1)[0]
    rest = head[len(name) :] + " " + rest
    catalog, offered = callable_skills(cfg, cwd, reserved=reserved)
    skill = next((s for s in offered if s.name == name), None)
    if catalog is None or skill is None:
        return None
    try:
        return await skill_task(catalog, skill, cwd, rest)
    except SkillLoadError:
        return None


__all__ = ["SkillLoadError", "callable_skills", "expand_skill_command", "skill_task"]
