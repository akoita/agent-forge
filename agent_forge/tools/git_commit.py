"""git_commit tool — create a commit from staged workspace changes."""

from __future__ import annotations

import asyncio
import shlex
import subprocess
import time
from typing import TYPE_CHECKING, Any

from agent_forge.host_git import safe_git_argv
from agent_forge.tools.base import Tool, ToolResult
from agent_forge.workspace_root import sandbox_root

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox


_IDENTITY_KEYS = ("user.name", "user.email")
_NO_IDENTITY = (
    "Git does not know who commits. Ask the user to set user.name and user.email on "
    "their computer, with 'git config --global', or in this repository. Do not make up "
    "an identity."
)


def _host_identity(folder: str) -> dict[str, str]:
    """The name and email that Git uses in *folder* on this computer, and nothing else."""
    found: dict[str, str] = {}
    for key in _IDENTITY_KEYS:
        try:
            done = subprocess.run(  # noqa: S603
                safe_git_argv(folder, "config", "--get", key),
                cwd=folder,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            continue
        value = done.stdout.strip()
        if done.returncode == 0 and value:
            found[key] = value
    return found


class GitCommitTool(Tool):
    """Commit already-staged changes with a validated commit message."""

    #: Stop lets git finish: a killed git leaves its lock behind.
    stop_grace_seconds = 10.0

    def __init__(self, *, as_host_user: bool = False) -> None:
        """Create the tool.

        Args:
            as_host_user: Commit with the Git name and email of this computer's
                user, which the sandbox cannot see. Leave it off where the
                computer's user is not the one the agent works for.
        """
        self._as_host_user = as_host_user

    async def _identity_options(self, sandbox: Sandbox) -> str:
        folder = sandbox.host_workspace_path if self._as_host_user else None
        if not folder:
            return ""
        identity = await asyncio.to_thread(_host_identity, folder)
        return "".join(f" -c {shlex.quote(f'{key}={value}')}" for key, value in identity.items())

    @property
    def name(self) -> str:
        return "git_commit"

    @property
    def description(self) -> str:
        return "Create a git commit from staged changes with the given message, in the user's name"

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "Commit message for the staged changes",
                },
            },
            "required": ["message"],
        }

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Commit staged changes after validating the message and staging state."""
        message = str(arguments.get("message", "")).strip()
        if not message:
            return ToolResult(output="", error="Missing required argument: message", exit_code=1)
        if "\x00" in message:
            return ToolResult(
                output="",
                error="Invalid commit message: contains NUL byte",
                exit_code=1,
            )

        start = time.monotonic()
        status = await sandbox.exec(
            f"git -C {shlex.quote(sandbox_root(sandbox))} diff --cached --quiet", timeout_seconds=30
        )
        if status.exit_code == 0:
            elapsed_ms = int((time.monotonic() - start) * 1000)
            return ToolResult(
                output="",
                error="No staged changes to commit.",
                exit_code=1,
                execution_time_ms=elapsed_ms,
            )
        if status.exit_code not in {0, 1}:
            elapsed_ms = int((time.monotonic() - start) * 1000)
            return ToolResult(
                output="",
                error=status.stderr or "Unable to inspect staged changes",
                exit_code=status.exit_code,
                execution_time_ms=elapsed_ms,
            )

        result = await sandbox.exec(
            f"git -C {shlex.quote(sandbox_root(sandbox))}"
            f"{await self._identity_options(sandbox)} commit -m {shlex.quote(message)}",
            timeout_seconds=30,
        )
        elapsed_ms = int((time.monotonic() - start) * 1000)
        if result.exit_code != 0:
            unknown = "Please tell me who you are" in result.stderr
            return ToolResult(
                output=result.stdout,
                error=_NO_IDENTITY if unknown else result.stderr or "git commit failed",
                exit_code=result.exit_code,
                execution_time_ms=elapsed_ms,
            )
        return ToolResult(
            output=result.stdout or f"Created commit with message: {message}",
            exit_code=0,
            execution_time_ms=elapsed_ms,
        )
