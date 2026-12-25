"""What has been typed into each terminal session, so that whole lines are judged.

A command can reach a shell in pieces, one ``shell_write`` at a time. This keeps
the part that has not been run yet, so the approval gate and the blocklist read
the line the shell will read.
"""

from __future__ import annotations

import re
import shlex
from collections import OrderedDict
from dataclasses import dataclass

#: Programs that read their input as commands.
_SHELLS = frozenset({"ash", "bash", "dash", "fish", "ksh", "sh", "zsh"})
_MAX_SESSIONS = 64
_MAX_PENDING_CHARS = 16 * 1024
#: Control characters that change what a line says, so it cannot be read as typed.
#: Enter, Ctrl-C and Ctrl-D are left out.
_EDITING_RE = re.compile(r"[^\S\r\n ]|[\x00-\x02\x05-\x09\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


@dataclass
class _Session:
    shell: bool = True
    pty: bool = True
    pending: str = ""
    #: More was typed without Enter than is kept.
    overflowed: bool = False


@dataclass(frozen=True)
class TypedLine:
    """What one write would give the program, with what was typed before it."""

    text: str
    #: Nothing runs yet: plain text in a terminal, still waiting for Enter.
    waiting: bool
    #: The program reads its input as commands.
    shell: bool
    #: The text cannot be read as typed.
    unreadable: bool


_sessions: OrderedDict[str, _Session] = OrderedDict()


def _runs_a_shell(command: str) -> bool:
    try:
        words = shlex.split(command)
    except ValueError:
        return True
    return any(word.rsplit("/", 1)[-1] in _SHELLS for word in words)


def _session(session_id: str) -> _Session:
    """The record of *session_id*. An unknown session counts as a shell."""
    return _sessions.get(session_id) or _Session()


def _store(session_id: str, session: _Session) -> None:
    _sessions[session_id] = session
    _sessions.move_to_end(session_id)
    while len(_sessions) > _MAX_SESSIONS:
        _sessions.popitem(last=False)


def opened(session_id: str, command: str, *, pty: bool) -> None:
    """Record the program a new terminal session runs."""
    _store(session_id, _Session(shell=_runs_a_shell(command), pty=pty))


def _joined(session: _Session, data: str) -> str:
    text = (session.pending + data).replace("\r\n", "\n").replace("\r", "\n")
    if session.pty:
        # Ctrl-C drops the line typed so far.
        text = re.sub(r"[^\n]*\x03", "", text)
    return text


def typed(session_id: str, data: str) -> TypedLine:
    """Read *data* as the program would, after what was typed before it."""
    session = _session(session_id)
    text = _joined(session, data).replace("\\\n", "")
    return TypedLine(
        text=text.replace("\x04", ""),
        waiting=session.pty and not _CONTROL_RE.search(data),
        shell=session.shell,
        unreadable=session.shell and (session.overflowed or bool(_EDITING_RE.search(data))),
    )


def sent(session_id: str, data: str) -> None:
    """Keep what is left to run once *data* has been written."""
    session = _session(session_id)
    text = _joined(session, data)
    # A line ends at a newline that no backslash continues.
    pending = re.split(r"(?<!\\)\n", text)[-1]
    session.overflowed = len(pending) > _MAX_PENDING_CHARS or (
        session.overflowed and "\n" not in data and "\r" not in data and "\x03" not in data
    )
    session.pending = pending[-_MAX_PENDING_CHARS:]
    _store(session_id, session)
