"""A connected command-line tool, as the agent sees it (RFC 012, section 5).

It runs on the user's computer, because its sign-in is there. So only the
connected program runs, without a shell, in an empty folder with a small
environment, and every command the user did not accept as a read asks first.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import shlex
import signal
from typing import TYPE_CHECKING, Any

from agent_forge import host_programs
from agent_forge.config import MCPServerSettings
from agent_forge.connections.tool import ServiceTool, mark_untrusted, refused
from agent_forge.tools.base import ToolResult
from agent_forge.tools.mcp import build_stdio_env

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_forge.connections.model import Connection
    from agent_forge.connections.policy import Kind
    from agent_forge.sandbox.base import Sandbox

TIMEOUT_SECONDS = 120.0
_MAX_OUTPUT_BYTES = 200_000
# What a program needs to find its own sign-in and reach the network. No API key.
_PASSED_ON = [
    *("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"),
    *("DBUS_SESSION_BUS_ADDRESS", "SSL_CERT_FILE", "SSL_CERT_DIR"),
    *("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy"),
    *("APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "USERPROFILE", "SYSTEMROOT", "PATHEXT"),
]
_NO_TERMINAL = {"NO_COLOR": "1", "TERM": "dumb", "PAGER": "cat"}


def is_accepted_read(args: list[str], read_commands: list[str]) -> bool:
    """Whether *args* start with the words of a command the user accepted."""
    accepted = [words for item in read_commands if (words := item.split())]
    return any(args[: len(words)] == words for words in accepted)


class ProgramTool(ServiceTool):
    """Runs one connected program: its accepted reads, or anything else after a yes."""

    def __init__(
        self,
        connection: Connection,
        *,
        kind: Kind,
        folder: Path,
        token: str = "",
        facts: dict[str, str] | None = None,
        on_outside_text: Callable[[], None] | None = None,
        project_folder: str = "",
    ) -> None:
        super().__init__(
            connection.name,
            kind=kind,
            on_outside_text=on_outside_text,
            project_folder=project_folder,
        )
        self._service = connection.service
        self._folder = folder
        self._token = token
        self._facts = facts or {}

    @property
    def name(self) -> str:
        """Registered name, ``cli__<connection>__read`` or ``cli__<connection>__run``."""
        return f"cli__{self._source}__{'read' if self._kind == 'read' else 'run'}"

    @property
    def description(self) -> str:
        """What the program is, where it runs and which commands it accepts."""
        parts = [f"Run `{os.path.basename(self._service.program)}` on the user's computer."]
        if self._kind == "read":
            accepted = "; ".join(self._service.read_commands)
            parts.append(f"Only for commands that start with: {accepted}. They run at once.")
        else:
            parts.append("The user sees the full command and approves each call.")
            if self._service.read_commands:
                parts.append(f"To look something up, try cli__{self._source}__read first.")
        parts.append(
            "There is no shell and no terminal, and it starts in an empty folder, so name the "
            "project in the arguments and avoid commands that prompt or open an editor."
        )
        if self._facts:
            parts.append(
                f"The project's repository is {self._facts['repo.path']} "
                f"on {self._facts['repo.host']}."
            )
        return " ".join(parts)

    @property
    def parameters(self) -> dict[str, Any]:
        """The arguments, and text for the program's standard input."""
        return {
            "type": "object",
            "properties": {
                "args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Arguments, one per item, without the program's name.",
                },
                "stdin": {
                    "type": "string",
                    "description": "Text for the program's standard input, such as a long body.",
                },
            },
            "required": ["args"],
        }

    @property
    def no_approver_reason(self) -> str:
        """What the agent and the user read when nobody can approve a command."""
        return "Nobody can approve it in this run. Only the accepted read commands work here."

    def approval_summary(self, arguments: dict[str, Any]) -> str:
        """Say what runs, and where."""
        del arguments
        return f"Run {self._source} on your computer, outside the sandbox: {self._service.program}"

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Run the program with these arguments and return what it printed."""
        del sandbox
        args, stdin = arguments.get("args"), arguments.get("stdin") or ""
        if (
            not isinstance(args, list)
            or not all(isinstance(item, str) and "\0" not in item for item in args)
            or not isinstance(stdin, str)
        ):
            return refused("Give 'args' as a list of text arguments, and 'stdin' as text.")
        if self._kind == "read" and not is_accepted_read(args, self._service.read_commands):
            return refused(
                f"'{shlex.join(args)}' is not an accepted read. Use cli__{self._source}__run, "
                "which asks the user."
            )
        try:
            code, output, errors = await self._run(args, stdin)
        except TimeoutError:
            return refused(f"It did not finish within {int(TIMEOUT_SECONDS)} seconds.")
        except OSError as exc:
            return refused(f"Could not start {self._service.program}: {exc.strerror or exc}")
        self._saw_outside_text()
        failed = errors or f"It ended with code {code}." if code else None
        # A program that succeeds may still print notes on standard error.
        shown = output if code or not errors else f"{output}\n{errors}".strip()
        return ToolResult(
            output=mark_untrusted(self._source, shown) if shown else "",
            error=mark_untrusted(self._source, failed) if failed else None,
            exit_code=code,
        )

    async def _run(self, args: list[str], stdin: str) -> tuple[int, str, str]:
        env = build_stdio_env(
            MCPServerSettings(
                command=self._service.program, expand_env=False, env_passthrough=_PASSED_ON
            )
        )
        env.update(_NO_TERMINAL)
        if self._token:
            env[self._service.token_env] = self._token
        # A path stored earlier can lie inside a project opened since.
        program = host_programs.find_program(self._service.program)
        if program is None:
            raise FileNotFoundError(errno.ENOENT, host_programs.why_missing(self._service.program))
        process = await asyncio.create_subprocess_exec(
            program,
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self._folder,
            env=env,
            start_new_session=True,
        )
        try:
            output, errors = await asyncio.wait_for(
                process.communicate(stdin.encode()), timeout=TIMEOUT_SECONDS
            )
        finally:
            if process.returncode is None:
                _kill_group(process)
                await process.wait()
        return process.returncode or 0, _text(output), _text(errors)


def _kill_group(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()


def _text(raw: bytes) -> str:
    text = raw[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
    return f"{text}\n[The rest was cut.]" if len(raw) > _MAX_OUTPUT_BYTES else text
