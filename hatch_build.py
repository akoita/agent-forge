"""Build hook: ship the built Studio UI in the wheel and the sdist (#736).

``apps/studio/dist`` is ignored by Git, so hatchling leaves it out by default.
The sdist keeps its path, because ``python -m build`` builds the wheel from the
unpacked sdist. The wheel holds it at ``agent_forge/studio_dist``. Without a
built UI, as in most development installs, the hook adds nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

STUDIO_DIST = "apps/studio/dist"


class CustomBuildHook(BuildHookInterface):  # type: ignore[type-arg]
    """Add the built Studio UI to a standard wheel or an sdist."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Map the UI folder into the archive, except for an editable install."""
        dist = Path(self.root) / STUDIO_DIST
        if version == "editable" or not (dist / "index.html").is_file():
            return
        target = STUDIO_DIST if self.target_name == "sdist" else "agent_forge/studio_dist"
        build_data["force_include"][str(dist)] = target
