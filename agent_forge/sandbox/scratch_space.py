"""The in-memory folders of a Docker sandbox, and what a command that fills them is told."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from agent_forge.sandbox.base import ExecResult

TMP_SIZE: Final = "128m"
CACHE_SIZE: Final = "1g"

_DISK_FULL: Final = "no space left on device"
_KILLED: Final = 137  # 128 + SIGKILL, which the kernel sends when memory runs out


def explain_full_sandbox(result: ExecResult, memory_limit: str) -> ExecResult:
    """Add what to do to a failed command that ran out of space or memory.

    Args:
        result: The command's result, returned unchanged when neither applies.
        memory_limit: The container's memory limit, as configured.
    """
    if result.exit_code == 0:
        return result
    if _DISK_FULL in f"{result.stdout}\n{result.stderr}".lower():
        note = (
            f"The sandbox keeps $HOME, $TMPDIR and /cache in memory: /cache and $TMPDIR hold "
            f"{CACHE_SIZE} each, /tmp holds {TMP_SIZE}. Delete what is no longer needed there. If "
            "the file is in the project, this computer's disk is full."
        )
    elif result.exit_code == _KILLED:
        note = (
            f"The command was killed. The usual cause is the sandbox's memory limit, "
            f"{memory_limit}, which files in /cache and /tmp count against. Delete what is no "
            "longer needed there, use fewer parallel jobs, or ask the user to raise "
            "memory_limit under [sandbox]."
        )
    else:
        return result
    gap = "" if not result.stderr or result.stderr.endswith("\n") else "\n"
    return replace(result, stderr=f"{result.stderr}{gap}[sandbox] {note}\n")


__all__ = ["CACHE_SIZE", "TMP_SIZE", "explain_full_sandbox"]
