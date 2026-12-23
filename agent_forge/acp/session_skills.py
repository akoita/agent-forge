"""How ACP clients see skills: entries in ``available_commands_update`` (#626).

Skill lookup and the turn a ``/<skill> request`` starts are shared with terminal
chat, in :mod:`agent_forge.skills.commands`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent_forge.acp.protocol import ACP_AVAILABLE_COMMANDS
from agent_forge.skills import commands

if TYPE_CHECKING:
    from pathlib import Path

_BUILT_IN = frozenset(str(item["name"]) for item in ACP_AVAILABLE_COMMANDS)
_MAX_DESCRIPTION = 160


def skill_commands(cfg: Any, cwd: str | Path | None) -> list[dict[str, Any]]:
    """ACP command descriptors for the skills of the session's folder."""
    listed: list[dict[str, Any]] = []
    for skill in commands.callable_skills(cfg, cwd, reserved=_BUILT_IN)[1]:
        text = skill.description
        if len(text) > _MAX_DESCRIPTION:
            text = text[: _MAX_DESCRIPTION - 1].rstrip() + "…"
        listed.append(
            {
                "name": skill.name,
                "description": text,
                "input": {"hint": "what to do with this skill"},
                "_meta": {"agentForge": {"kind": "skill", "scope": skill.scope}},
            }
        )
    return listed


async def expand_skill_command(cfg: Any, cwd: str | Path | None, prompt: str) -> str | None:
    """The turn's task when *prompt* calls a skill; ACP's own commands keep their names."""
    return await commands.expand_skill_command(cfg, cwd, prompt, reserved=_BUILT_IN)


__all__ = ["expand_skill_command", "skill_commands"]
