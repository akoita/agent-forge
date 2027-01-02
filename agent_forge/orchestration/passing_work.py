"""The last version of a worker's change that passed its check (#1057).

A worker that passes its check can go on editing and end with work that fails
it. So the change is noted each time the ticket's own command passes inside the
run. When the final version fails, the noted one is checked on a clean copy, and
is used only when it passes there. The note decides nothing by itself.
"""

from __future__ import annotations

import contextlib
import copy
from typing import TYPE_CHECKING, Any

from agent_forge.orchestration.super_agent_work import _git_sync

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.sandbox.base import Sandbox
    from agent_forge.tools.base import ToolRegistry, ToolResult

SHELL_TOOL = "run_shell"

PASSED_NOTE = (
    "\n\n[This command decides whether your work is accepted, and it passes now. This version "
    "is kept. If the goal is met, stop here. If you change anything else, run the command again.]"
)


class PassingWork:
    """Notes a run's change when its check passes inside the run."""

    def __init__(self, command: str, capture: Callable[[], Awaitable[str]]) -> None:
        self.command = " ".join(command.split())
        self.patch = ""
        self._capture = capture

    def watch(self, tools: ToolRegistry) -> None:
        """Make the shell of *tools* note the change when the check's command succeeds."""
        if not self.command or not tools.has(SHELL_TOOL):
            return
        # A copy: the parent's tool is shared with other workers.
        shell: Any = copy.copy(tools.get(SHELL_TOOL))
        run = shell.execute

        async def _execute(arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
            result: ToolResult = await run(arguments, sandbox)
            asked = " ".join(str(arguments.get("command") or "").split())
            if result.exit_code == 0 and not result.error and self.command in asked:
                # Best effort: a version that cannot be noted is no reason to stop the run.
                with contextlib.suppress(Exception):
                    self.patch = await self._capture()
                    result.output += PASSED_NOTE
            return result

        shell.execute = _execute
        tools.register(shell, replace=True)


def left_out(repo_root: Path, used: str, final: str) -> list[str]:
    """Return the files that differ between the version *used* and the *final* one."""
    found = _git_sync(repo_root, "diff", "--name-only", "-z", used, final, "--")
    return [name for name in found.stdout.decode(errors="replace").split("\0") if name]


__all__ = ["PASSED_NOTE", "PassingWork", "left_out"]
