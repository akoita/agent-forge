"""Build hook: ship the built Studio UI, and ``forge-sandbox`` in a Linux wheel.

Studio (#736):

``apps/studio/dist`` is ignored by Git, so hatchling leaves it out by default.
The sdist keeps its path, because ``python -m build`` builds the wheel from the
unpacked sdist. The wheel holds it at ``agent_forge/studio_dist``. Without a
built UI, as in most development installs, the hook adds nothing.

``forge-sandbox`` (#882): when ``FORGE_SANDBOX_WHEEL_BINARY`` names a built
binary and ``FORGE_SANDBOX_WHEEL_PLATFORM`` its platform tag, such as
``manylinux_2_17_x86_64.musllinux_1_1_x86_64``, the wheel holds the binary at
``agent_forge/sandbox/bin/forge-sandbox`` and is tagged for that platform.
Without both, the wheel is the pure-Python one and the sandbox uses bubblewrap.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

STUDIO_DIST = "apps/studio/dist"
FORGE_BINARY_ENV = "FORGE_SANDBOX_WHEEL_BINARY"
FORGE_PLATFORM_ENV = "FORGE_SANDBOX_WHEEL_PLATFORM"
FORGE_BINARY_TARGET = "agent_forge/sandbox/bin/forge-sandbox"


class CustomBuildHook(BuildHookInterface):  # type: ignore[type-arg]
    """Add the built Studio UI to a standard wheel or an sdist."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Map the UI folder into the archive, except for an editable install."""
        if version == "editable":
            return
        dist = Path(self.root) / STUDIO_DIST
        if (dist / "index.html").is_file():
            target = STUDIO_DIST if self.target_name == "sdist" else "agent_forge/studio_dist"
            build_data["force_include"][str(dist)] = target
        if self.target_name == "wheel":
            self._add_forge_sandbox(build_data)

    def _add_forge_sandbox(self, build_data: dict[str, Any]) -> None:
        """Put the named binary in the wheel and tag the wheel for its platform."""
        binary = os.environ.get(FORGE_BINARY_ENV, "").strip()
        platform_tag = os.environ.get(FORGE_PLATFORM_ENV, "").strip()
        if not binary and not platform_tag:
            return
        if not binary or not platform_tag:
            msg = f"Set both {FORGE_BINARY_ENV} and {FORGE_PLATFORM_ENV}, or neither."
            raise ValueError(msg)
        if not os.access(binary, os.X_OK):
            msg = f"{FORGE_BINARY_ENV} does not name an executable file: {binary}"
            raise ValueError(msg)
        build_data["force_include"][binary] = FORGE_BINARY_TARGET
        build_data["pure_python"] = False
        build_data["tag"] = f"py3-none-{platform_tag}"
