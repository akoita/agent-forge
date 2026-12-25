"""run_shell tool — executes shell commands in the sandbox."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any

from agent_forge.sandbox.output_stream import exec_keeping_output
from agent_forge.tools.base import Tool, ToolResult
from agent_forge.tools.sandbox_permission import refused_hosts_note

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox

_MAX_OUTPUT_BYTES = 50 * 1024  # 50 KB
_MAX_TIMEOUT = 600  # for a sandbox that states no limit of its own

# Dangerous command patterns
_BLOCKLIST: list[re.Pattern[str]] = [
    re.compile(r"rm\s+-rf\s+/(?:\s|$)"),
    re.compile(r":\(\)\{\s*:\|\:&\s*\};:"),  # fork bomb
    re.compile(r"\bmkfs\b"),
    re.compile(r"\bdd\s+if=/dev/"),
    re.compile(r"\bshutdown\b"),
]


# A command that prints its own status (`...; echo "EXIT: ${PIPESTATUS[0]}"`)
# exits 0 whatever the status was. Its last reported status is the real one.
_REPORTS_STATUS = re.compile(r"\$\?|\$\{?PIPESTATUS")
_STATUS_LINE = re.compile(
    r"^\s*(?:exit(?:[ _]?code)?|status|rc|return code)\s*[:=]\s*(\d{1,3})\s*$",
    re.IGNORECASE,
)


def reported_exit_code(command: str, output: str) -> int | None:
    """Return the status a command printed about itself, or None.

    Models often run checks as ``pytest | tail; echo "EXIT: $?"``, which makes
    the shell exit 0 even when the tests failed. When the command echoes
    ``$?`` or ``PIPESTATUS`` and the last non-empty output line is a status
    line such as ``EXIT: 1``, that number is the command's real status.
    """
    if not _REPORTS_STATUS.search(command):
        return None
    for line in reversed(output.splitlines()):
        if line.strip():
            match = _STATUS_LINE.match(line)
            return int(match.group(1)) if match else None
    return None


def check_shell_blocklist(command: str) -> str | None:
    """Return a refusal message if ``command`` matches a dangerous pattern."""
    for pattern in _BLOCKLIST:
        if pattern.search(command):
            return f"Command blocked: matches dangerous pattern '{pattern.pattern}'"
    return None


class RunShellTool(Tool):
    """Execute a shell command inside the sandboxed workspace."""

    #: The agent loop shows this tool's output live while the command runs.
    streams_output = True
    shows_command_output = True

    @property
    def name(self) -> str:
        return "run_shell"

    @property
    def description(self) -> str:
        return (
            "Run one shell command in the sandbox and return its "
            "output and exit status. Output past 50 KB is cut and marked. The command is "
            "stopped after timeout_seconds (default 30), and what it printed until then is "
            "returned. For servers or watchers that keep "
            "running, use shell_start where it is available instead. A pipeline's status "
            "is its last command's (`make test | tail` reports tail's), so use "
            "`set -o pipefail` or `${PIPESTATUS[0]}` when the first command's status matters."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Shell command to execute",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "description": (
                        "Timeout in seconds (default: 30). The sandbox caps it: at 300 "
                        "unless your instructions or the user name another limit"
                    ),
                    "default": 30,
                },
            },
            "required": ["command"],
        }

    def time_limit_seconds(self, arguments: dict[str, Any], sandbox: Sandbox) -> int:
        """When this command is stopped: the model's choice, capped by the sandbox."""
        timeout_cap = getattr(sandbox, "timeout_cap_seconds", _MAX_TIMEOUT)
        if not isinstance(timeout_cap, int) or timeout_cap <= 0:
            timeout_cap = _MAX_TIMEOUT
        return int(min(arguments.get("timeout_seconds", 30), timeout_cap))

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Run a shell command with timeout and output truncation."""
        command = arguments.get("command", "")
        timeout = self.time_limit_seconds(arguments, sandbox)

        if not command:
            return ToolResult(output="", error="Missing required argument: command", exit_code=1)

        blocked = check_shell_blocklist(command)
        if blocked is not None:
            return ToolResult(output="", error=blocked, exit_code=1)

        start = time.monotonic()
        refused_before = len(_refused_hosts(sandbox))
        result = await exec_keeping_output(sandbox, command, timeout_seconds=timeout)
        elapsed_ms = int((time.monotonic() - start) * 1000)

        output = result.stdout
        stderr = _with_note(result.stderr, sandbox, refused_before)
        raw_bytes = output.encode("utf-8", errors="replace")
        total_bytes = len(raw_bytes)
        metadata: dict[str, Any] = {
            "truncated": False,
            "total_bytes": total_bytes,
            "returned_bytes": total_bytes,
            "bytes_elided": 0,
        }

        if total_bytes > _MAX_OUTPUT_BYTES:
            head = raw_bytes[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
            if "\n" in head:
                head = head.rsplit("\n", 1)[0]
            returned_bytes = len(head.encode("utf-8", errors="replace"))
            bytes_elided = total_bytes - returned_bytes
            hint = (
                "Output exceeded 50KB cap. Re-run with shell_start and paginate "
                "using shell_poll(session_id=..., offset=...) for full output."
            )
            metadata = {
                "truncated": True,
                "total_bytes": total_bytes,
                "returned_bytes": returned_bytes,
                "bytes_elided": bytes_elided,
                "hint": hint,
            }
            output = (
                f"{head}\n\n"
                f"[WARNING: Output truncated ({returned_bytes} of {total_bytes} bytes returned; "
                f"{bytes_elided} bytes elided). {hint}]"
            )

        exit_code = result.exit_code
        reported = reported_exit_code(command, result.stdout) if exit_code == 0 else None
        if reported:
            # The shell's 0 came from the trailing echo, not from the check.
            exit_code = reported
            metadata["masked_exit_code"] = reported

        return ToolResult(
            output=output,
            error=stderr,
            exit_code=exit_code,
            execution_time_ms=elapsed_ms,
            metadata=metadata,
        )


def _refused_hosts(sandbox: Sandbox) -> list[str]:
    reader = getattr(sandbox, "refused_hosts", None)
    found = reader() if callable(reader) else None
    return found if isinstance(found, list) else []


def _with_note(stderr: str, sandbox: Sandbox, refused_before: int) -> str | None:
    """*stderr* plus the hosts the sandbox refused while the command ran."""
    if len(_refused_hosts(sandbox)) <= refused_before:
        return stderr or None
    note = refused_hosts_note(sandbox, refused_before)
    if not note:
        return stderr or None
    return "\n".join(part for part in (stderr.rstrip("\n"), note) if part)
