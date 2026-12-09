"""Skills bundled with Agent Forge, in the Agent Skills ``SKILL.md`` format.

Each skill lives in ``agent_forge/skills/<name>/SKILL.md``: YAML front matter
with ``name`` and ``description``, then the instructions. Code reads a bundled
skill's body with :func:`bundled_skill_body`. Skills in a project or the user's
home are discovered by :mod:`agent_forge.skills.loader` (#285).
"""

from __future__ import annotations

from functools import cache
from importlib import resources


def split_front_matter(text: str) -> tuple[str, str]:
    """Split a ``SKILL.md`` into its front matter and its body.

    Returns:
        The YAML between the ``---`` lines, and the body after them, stripped.

    Raises:
        ValueError: The text does not start with front matter.
    """
    if not text.startswith("---\n"):
        msg = "SKILL.md must start with YAML front matter between '---' lines."
        raise ValueError(msg)
    end = text.find("\n---\n", 4)
    if end < 0:
        msg = "SKILL.md front matter is not closed with '---'."
        raise ValueError(msg)
    return text[4:end], text[end + 5 :].strip()


@cache
def bundled_skill_body(name: str) -> str:
    """The instructions of the bundled skill *name*, without its front matter."""
    text = (resources.files(__name__) / name / "SKILL.md").read_text(encoding="utf-8")
    return split_front_matter(text)[1]


__all__ = ["bundled_skill_body", "split_front_matter"]
