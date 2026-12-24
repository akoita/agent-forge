"""Use the ``PATH`` of the user's own terminal when no terminal started us.

A program started from an icon gets a login shell at best, and many shell start
files stop early unless the shell is interactive. Folders added there are then
missing, so tools that work in the user's terminal are "not found" for every
command the agent runs and for the check of its work.

Only ``PATH`` is read. No other variable is taken, since those may hold secrets,
and a sandbox mounts nothing more because of it.
"""

from __future__ import annotations

import contextlib
import os
import pwd
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import structlog

logger = structlog.get_logger(__name__)

_MARKER = "__agent_forge_path__"
_TIMEOUT_SECONDS = 10.0


def adopt_terminal_path(*, timeout: float = _TIMEOUT_SECONDS) -> None:
    """Set this process's ``PATH`` to the one the user's terminal has.

    Call it once at startup, before threads or sandboxes start, and only when a
    host program rather than a terminal started this process. Folders already on
    ``PATH`` stay on it, and ``PATH`` is left alone when the shell cannot answer.
    """
    found = _terminal_path(timeout)
    if found is None:
        logger.warning("terminal_path_unavailable")
        return
    os.environ["PATH"] = _merge_paths(found, os.environ.get("PATH", ""))


def _merge_paths(first: str, second: str) -> str:
    """Join two ``PATH`` values, keeping order and dropping repeats.

    Empty and relative entries mean "the current folder", which can be a project
    the user does not trust, so they are dropped too.
    """
    entries = [*first.split(os.pathsep), *second.split(os.pathsep)]
    return os.pathsep.join(dict.fromkeys(entry for entry in entries if os.path.isabs(entry)))


def _terminal_path(timeout: float) -> str | None:
    """Ask the user's shell, started as a terminal starts it, for its ``PATH``."""
    # printenv, not $PATH: some shells hold it as a list and print it with spaces.
    script = f"echo {_MARKER}; /usr/bin/env printenv PATH; echo {_MARKER}"
    # A file, not a pipe: a program left running by a start file would hold a pipe open.
    with tempfile.TemporaryFile() as output:
        try:
            process = subprocess.Popen(  # noqa: S603 — the user's own shell
                [_user_shell(), "-ilc", script],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.DEVNULL,
                cwd=Path.home(),
                # An interactive shell would otherwise take over our terminal, if any.
                start_new_session=True,
            )
        except (OSError, RuntimeError):
            return None
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            return None
        output.seek(0)
        text = output.read().decode(sys.getfilesystemencoding(), "surrogateescape")
    # Start files may print too, so only what stands between the markers counts.
    parts = text.split(f"{_MARKER}\n")
    return parts[1].strip("\n") or None if len(parts) == 3 else None


def _user_shell() -> str:
    shell = os.environ.get("SHELL", "")
    if not shell:
        with contextlib.suppress(KeyError):
            shell = pwd.getpwuid(os.getuid()).pw_shell
    return shell or "/bin/sh"
