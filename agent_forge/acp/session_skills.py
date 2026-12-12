"""Skills as slash commands in ACP sessions (#626).

ACP lists what a user can type after ``/`` in ``available_commands_update``.
Each skill is offered there, so Studio and editors show skills in their own
command menu. A prompt that starts with ``/<skill>`` loads that skill's
instructions for the turn, as ``/skill <name>`` does in ``agent-forge chat``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent_forge.acp.protocol import ACP_AVAILABLE_COMMANDS
from agent_forge.plugins import skills_for

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.skills.loader import Skill, SkillCatalog

_BUILT_IN = frozenset(str(item["name"]) for item in ACP_AVAILABLE_COMMANDS)
_MAX_COMMANDS = 100
_MAX_DESCRIPTION = 160


def _offered(cfg: Any, cwd: str | Path | None) -> tuple[SkillCatalog | None, list[Skill]]:
    """Skills a user can call by name; one named like a built-in command is left out."""
    catalog = skills_for(cfg, cwd) if cwd else None
    if catalog is None:
        return None, []
    skills = sorted(catalog.skills.values(), key=lambda s: s.name)
    offered = [s for s in skills if s.name not in _BUILT_IN and " " not in s.name]
    return catalog, offered[:_MAX_COMMANDS]


def skill_commands(cfg: Any, cwd: str | Path | None) -> list[dict[str, Any]]:
    """ACP command descriptors for the skills of the session's folder."""
    commands: list[dict[str, Any]] = []
    for skill in _offered(cfg, cwd)[1]:
        text = skill.description
        if len(text) > _MAX_DESCRIPTION:
            text = text[: _MAX_DESCRIPTION - 1].rstrip() + "…"
        commands.append(
            {
                "name": skill.name,
                "description": text,
                "input": {"hint": "what to do with this skill"},
                "_meta": {"agentForge": {"kind": "skill", "scope": skill.scope}},
            }
        )
    return commands


async def expand_skill_command(cfg: Any, cwd: str | Path | None, prompt: str) -> str | None:
    """The turn's task when *prompt* starts with ``/<skill>``, else ``None``.

    The skill's instructions are placed before the user's request. The
    transcript keeps what the user typed.
    """
    stripped = prompt.strip()
    if not stripped.startswith("/"):
        return None
    head, _, rest = stripped[1:].partition(" ")
    name = head.split("\n", 1)[0]
    rest = (head[len(name) :] + " " + rest).strip()
    catalog, offered = _offered(cfg, cwd)
    skill = next((s for s in offered if s.name == name), None)
    if catalog is None or skill is None:
        return None
    from agent_forge.tools.activate_skill import ActivateSkillTool

    loaded = await ActivateSkillTool(catalog, cwd).render_activation(skill, None)
    if loaded.error:
        return None
    request = rest or f"Apply the {skill.name} skill to this project."
    return f"{loaded.output}\n\nFollow the skill above for this request:\n{request}"


__all__ = ["expand_skill_command", "skill_commands"]
