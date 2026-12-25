"""What has been typed into each terminal session, so that whole lines are judged.

A command can reach a shell in pieces, one ``shell_write`` at a time. This keeps
the part that has not been run yet, so the approval gate and the blocklist read
the line the shell will read.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass

#: Names of programs that read their input as commands.
_SHELL_NAME_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:ash|bash|csh|dash|fish|ksh|mksh|rbash|sh|tcsh|zsh)(?![A-Za-z0-9_])"
)
#: A program named by a variable, which may well be a shell.
_VARIABLE_PROGRAM_RE = re.compile(
    r"(?:^|[;&|\n(`{]|\b(?:exec|env|nohup)\s)\s*(?:\w+=\S*\s+)*[\"']?\$"
)
_MAX_SESSIONS = 64
_MAX_PENDING_CHARS = 16 * 1024
#: Control characters that change what a line says, so it cannot be read as typed.
#: Enter, Ctrl-C and Ctrl-D are left out.
_EDITING_RE = re.compile(r"[^\S\r\n ]|[\x00-\x02\x05-\x09\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_LINE_END_RE = re.compile(r"(?<!\\)\n")
#: What may follow ``!`` without it standing for an earlier command.
_PLAIN_AFTER_BANG = ("", " ", "\t", "=", "(")


@dataclass
class _Session:
    shell: bool = True
    pty: bool = True
    pending: str = ""
    #: The line as it reads if Ctrl-C did not clear it, until a line ends.
    kept: str | None = None
    #: More was typed without Enter than is kept.
    overflowed: bool = False
    #: A write failed, so what reached the program is not known.
    uncertain: bool = False
    ended: bool = False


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
    #: A second reading, for a shell that did not clear the line on Ctrl-C.
    kept: str | None = None
    #: The start of the line is no longer known.
    cut: bool = False


_sessions: OrderedDict[str, _Session] = OrderedDict()


def _runs_a_shell(command: str) -> bool:
    return bool(_SHELL_NAME_RE.search(command) or _VARIABLE_PROGRAM_RE.search(command))


def _session(session_id: str) -> _Session:
    """The record of *session_id*.

    An unknown session counts as a shell whose line is not known.
    """
    return _sessions.get(session_id) or _Session(uncertain=True)


def _store(session_id: str, session: _Session) -> None:
    _sessions[session_id] = session
    _sessions.move_to_end(session_id)
    while len(_sessions) > _MAX_SESSIONS:
        del _sessions[_droppable()]


def _droppable() -> str:
    """The record to forget: an ended session, else one holding no part of a line."""
    older = list(_sessions.items())[:-1]
    for key, held in older:
        if held.ended:
            return key
    for key, held in older:
        if not (held.pending or held.kept or held.overflowed or held.uncertain):
            return key
    return older[0][0]


def opened(session_id: str, command: str, *, pty: bool) -> None:
    """Record the program a new terminal session runs."""
    _store(session_id, _Session(shell=_runs_a_shell(command), pty=pty))


def ended(session_id: str) -> None:
    """Note that the program of a terminal session has exited."""
    if session_id in _sessions:
        _sessions[session_id].ended = True


def _normalized(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _joined(session: _Session, data: str) -> str:
    text = _normalized(session.pending + data)
    if session.pty:
        # Ctrl-C drops the line typed so far.
        text = re.sub(r"[^\n]*\x03", "", text)
    return text


def _uncleared(session: _Session, data: str) -> str | None:
    """The same input read as if no Ctrl-C had cleared the line."""
    if not session.pty or (session.kept is None and "\x03" not in data):
        return None
    before = session.pending if session.kept is None else session.kept
    return _normalized(before + data).replace("\x03", "")


def _expands_history(line: str) -> bool:
    """Whether an interactive shell would put an earlier command into *line*."""
    if line.startswith("^"):
        return True
    double = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if char == '"':
            double = not double
        elif char == "'" and not double:
            closing = line.find("'", index + 1)
            if closing != -1:
                index = closing + 1
                continue
        elif char == "!":
            after = line[index + 1 : index + 2]
            before = line[:index]
            variable = before.endswith("${") or (before.endswith("$") and after != "!")
            if not (variable or after in _PLAIN_AFTER_BANG or (double and after == '"')):
                return True
        index += 1
    return False


def typed(session_id: str, data: str) -> TypedLine:
    """Read *data* as the program would, after what was typed before it."""
    session = _session(session_id)
    text = _joined(session, data).replace("\\\n", "")
    waiting = session.pty and not _CONTROL_RE.search(data)
    # The second reading matters once a line ends.
    kept = _uncleared(session, data) if "\n" in _normalized(data) else None
    if kept is not None:
        kept = kept.replace("\\\n", "")
    readings = [text] if kept is None else [text, kept]
    unreadable = (
        session.shell
        # Ctrl-C alone only clears the line.
        and not (data and not data.strip("\x03"))
        and (
            session.overflowed
            or session.uncertain
            or any(_EDITING_RE.search(reading) for reading in readings)
            or (
                session.pty
                and not waiting
                and any(_expands_history(line) for r in readings for line in r.split("\n"))
            )
        )
    )
    return TypedLine(
        text=text.replace("\x04", ""),
        waiting=waiting,
        shell=session.shell,
        unreadable=unreadable,
        kept=None if kept is None else kept.replace("\x04", ""),
        cut=session.overflowed,
    )


def sent(session_id: str, data: str, *, delivered: bool = True) -> None:
    """Keep what is left to run once *data* has been written.

    Args:
        session_id: The terminal session written to.
        data: The input of the write.
        delivered: False when the write failed, so it may or may not have arrived.
    """
    session = _session(session_id)
    # Whether a line ended after the last Ctrl-C.
    ended_line = len(_LINE_END_RE.split(_normalized(data.rsplit("\x03", 1)[-1]))) > 1
    uncleared = _uncleared(session, data)
    kept = (
        None
        if uncleared is None or (ended_line and delivered)
        else _LINE_END_RE.split(uncleared)[-1]
    )
    session.kept = None if kept is None else kept[-_MAX_PENDING_CHARS:]
    pending = _LINE_END_RE.split(_joined(session, data))[-1]
    entered = "\n" in data or "\r" in data
    # The mark stays while either reading of the line is cut.
    session.overflowed = max(len(pending), len(kept or "")) > _MAX_PENDING_CHARS or (
        session.overflowed and (kept is not None or (not entered and "\x03" not in data))
    )
    session.uncertain = not delivered or (session.uncertain and not entered)
    session.pending = pending[-_MAX_PENDING_CHARS:]
    _store(session_id, session)
