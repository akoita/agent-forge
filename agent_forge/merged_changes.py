"""Count the changes made with Agent Forge that reached a project's main branch.

A change is what one Super-Agent thread did, or what a chat session did up to
one landing. It counts once, when it is on the main branch as this computer
knows it: the local main branch, or its remote-tracking copy.

People land work in many ways: a merge, a squash, a pull request, or edits they
commit themselves. So there are two proofs, and the first that holds decides:

1. The commit Agent Forge recorded for the change is part of main.
2. Commits that reached main after the change began contain its lines, in the
   same files. Most of the lines are enough, because people touch up a change
   before they commit it.

Everything is read from files already on this computer. Nothing is sent, and
the remote is not asked. Session checkpoints are deleted after two weeks, so
each counted change is remembered as ids and a commit, without its text, and
the checkpoint store asks for a count before it deletes any.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import threading
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.host_git import safe_git_argv
from agent_forge.observability import get_logger

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from agent_forge.agent.session import DevSession, SessionStore
    from agent_forge.orchestration.super_agent import Ticket

_logger = get_logger("merged_changes")

#: Share of a change's lines that must be on main. Under five lines, all of them.
LINES_NEEDED = 0.8
#: Longest time spent reading main's commits, in seconds.
_READ_LIMIT = 45.0
#: The same when a turn waits for it.
_QUICK_READ_LIMIT = 10.0
_GIT_TIMEOUT = 60
#: More files than this are not passed to git as a filter.
_MAX_PATHS = 400
_RECORD_NAME = "merged-changes.json"
_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_COMMIT_MARK = "\x01"
_record_lock = threading.Lock()

#: One changed line: its file, ``+`` or ``-``, and its text without outer spaces.
_Line = tuple[str, str, str]


@dataclass(frozen=True)
class MergedChange:
    """One change that reached the main branch."""

    kind: Literal["session", "thread"]
    #: The session, thread or swarm that made it.
    id: str
    title: str
    #: When it reached the main branch, in ISO 8601 with a time zone.
    date: str
    #: The commit on the main branch that brought it.
    commit: str


@dataclass(frozen=True)
class MergedChanges:
    """The merged changes of one project, newest first."""

    #: The main branch, or empty when the project has none.
    branch: str = ""
    changes: list[MergedChange] = field(default_factory=list)
    #: Threads whose pull request was merged, but whose commit is not on this computer yet.
    not_pulled: int = 0
    #: Why nothing or not everything could be counted, or empty.
    note: str = ""

    def to_json(self) -> dict[str, Any]:
        """The form every interface shows."""
        return {
            "count": len(self.changes),
            "branch": self.branch,
            "changes": [asdict(change) for change in self.changes],
            "not_pulled": self.not_pulled,
            "note": self.note,
        }


@dataclass
class _Candidate:
    """A change that may have reached main."""

    kind: Literal["session", "thread"]
    id: str
    title: str
    #: Unix time it began: an older commit cannot contain it.
    started: float
    #: Commits recorded for it; one of them on main proves it.
    commits: tuple[str, ...] = ()
    lines: Counter[_Line] = field(default_factory=Counter)
    #: The session turn's checkpoint, which marks it as counted.
    turn: str = ""


@dataclass
class _Landing:
    """What the record keeps about one counted change."""

    kind: Literal["session", "thread"]
    id: str
    commit: str
    time: int
    turns: list[str] = field(default_factory=list)


def merged_changes(
    folder: str | Path,
    *,
    session_store: SessionStore | None = None,
    read_limit: float = _READ_LIMIT,
) -> MergedChanges:
    """List the changes made with Agent Forge that are on *folder*'s main branch.

    Blocking: call it from a worker thread in async code.

    Args:
        folder: The project folder.
        session_store: Where the chat sessions are kept; the default store when omitted.
        read_limit: Longest time to read main's commits, in seconds.
    """
    from agent_forge.agent.session import SessionStore

    root = Path(folder).resolve()
    top = _out(root, "rev-parse", "--show-toplevel")
    if not top:
        return MergedChanges(note="This folder is not a Git repository, so nothing is merged here.")
    branch, tips = _main_branch(root)
    if not tips:
        return MergedChanges(note="This project has no main branch yet.")
    on_main = set(_out(root, "rev-list", *tips).split())
    store = session_store or SessionStore()
    with _record_lock:
        kept = [item for item in _read_record(root) if item.commit in on_main]
        threads = _read_threads(root, kept, on_main)
        sessions = _session_candidates(root, store, kept, threads.lines)
        chain = _first_parents(root, tips)
        found = [
            landing
            for item in threads.candidates
            if (landing := _by_commit(root, item, on_main, chain)) is not None
        ]
        settled = {item.id for item in found}
        waiting = [c for c in threads.candidates if c.id not in settled and c.lines] + sessions
        by_lines, complete = _by_lines(Path(top), tips, waiting, read_limit)
        landings = _merge_landings([*kept, *found, *by_lines])
        _write_record(root, landings)
    landed_ids = {item.id for item in landings}
    titles = threads.titles
    titles.update({s.id: s.title for s in store.list_sessions(repo_path=root) if s.title})
    subjects = _subjects(root, [i.commit for i in landings if i.id not in titles])
    changes = [
        MergedChange(
            kind=item.kind,
            id=item.id,
            title=titles.get(item.id) or subjects.get(item.commit, "") or "Untitled",
            date=datetime.fromtimestamp(item.time, UTC).isoformat(),
            commit=item.commit,
        )
        for item in sorted(landings, key=lambda item: item.time, reverse=True)
    ]
    return MergedChanges(
        branch=branch,
        changes=changes,
        not_pulled=len(threads.not_pulled - landed_ids),
        note="" if complete else "Reading the main branch took too long, so some may be missing.",
    )


def remember_merged_changes(folder: str | Path) -> None:
    """Count now, because checkpoints that prove some changes are about to be deleted.

    A failure is logged: nobody asked for this count.
    """
    try:
        merged_changes(folder, read_limit=_QUICK_READ_LIMIT)
    except Exception as exc:  # noqa: BLE001 - it must never stop the caller
        _logger.info("merged_changes_not_counted", error=str(exc))


# -- the main branch --------------------------------------------------------


def _main_branch(root: Path) -> tuple[str, list[str]]:
    """The main branch's name and its commits: local, remote-tracking, or both."""
    named = _out(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    for name in dict.fromkeys([named.removeprefix("origin/"), "main", "master"]):
        if not name:
            continue
        shas = [
            _out(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
            for ref in (f"refs/heads/{name}", f"refs/remotes/origin/{name}")
        ]
        tips = [sha for sha in dict.fromkeys(shas) if sha]
        if len(tips) == 2:  # keep only the newer one when it contains the other
            for old, new in (tips, tips[::-1]):
                if _git(root, "merge-base", "--is-ancestor", old, new).returncode == 0:
                    tips = [new]
                    break
        if tips:
            return name, tips
    return "", []


def _first_parents(root: Path, tips: list[str]) -> list[list[tuple[str, int]]]:
    """For each tip, main's own commits, oldest first, with their times."""
    chains = []
    for tip in tips:
        out = _out(root, "rev-list", "--first-parent", "--reverse", "--timestamp", tip)
        chains.append([(sha, int(at)) for at, sha in (ln.split() for ln in out.splitlines())])
    return chains


def _by_commit(
    root: Path, item: _Candidate, on_main: set[str], chains: list[list[tuple[str, int]]]
) -> _Landing | None:
    """The commit that brought one of *item*'s recorded commits to main."""
    recorded = next((sha for sha in item.commits if sha in on_main), "")
    if not recorded:
        return None
    best: tuple[str, int] | None = None
    for chain in chains:
        # Once a commit is part of main it stays: search for the first that has it.
        low, high = 0, len(chain)
        while low < high:
            middle = (low + high) // 2
            has = _git(root, "merge-base", "--is-ancestor", recorded, chain[middle][0])
            if has.returncode == 0:
                high = middle
            else:
                low = middle + 1
        if low < len(chain) and (best is None or chain[low][1] < best[1]):
            best = chain[low]
    return _Landing(item.kind, item.id, *best) if best else None


class _LineSearch:
    """Finds the commit where enough of each candidate's lines have reached one branch."""

    def __init__(self, candidates: list[_Candidate]) -> None:
        self._candidates = candidates
        self._left = [Counter(item.lines) for item in candidates]
        self._missing = [sum(item.lines.values()) for item in candidates]
        self._may_miss = [total - math.ceil(total * LINES_NEEDED) for total in self._missing]
        self._wanted: dict[_Line, list[int]] = defaultdict(list)
        for number, item in enumerate(candidates):
            for line in item.lines:
                self._wanted[line].append(number)
        #: Per candidate found, by its number: the commit and its time.
        self.found: dict[int, tuple[str, int]] = {}

    def read(self, commit: str, at: int, lines: Counter[_Line]) -> None:
        """Take one more commit of the branch into account, in order."""
        touched: set[int] = set()
        for line, times in lines.items():
            for number in self._wanted.get(line, ()):
                if at < int(self._candidates[number].started):
                    continue
                used = min(times, self._left[number][line])
                self._left[number][line] -= used
                self._missing[number] -= used
                touched.add(number)
        for number in touched:
            if self._missing[number] <= self._may_miss[number]:
                self.found.setdefault(number, (commit, at))


def _by_lines(
    top: Path, tips: list[str], candidates: list[_Candidate], read_limit: float
) -> tuple[list[_Landing], bool]:
    """The candidates whose lines reached main, and whether all of main was read."""
    if not candidates:
        return [], True
    since = int(min(item.started for item in candidates))
    paths = sorted({path for item in candidates for path, _sign, _text in item.lines})
    deadline = time.monotonic() + read_limit
    best: dict[int, tuple[str, int]] = {}
    complete = True
    for tip in tips:
        search = _LineSearch(candidates)
        for commit, at, lines in _main_commits(top, tip, since, paths, deadline):
            if commit:
                search.read(commit, at, lines)
            else:
                complete = False
        for number, landing in search.found.items():
            if number not in best or landing[1] < best[number][1]:
                best[number] = landing
    return [
        _Landing(item.kind, item.id, *best[number], turns=[item.turn] if item.turn else [])
        for number, item in enumerate(candidates)
        if number in best
    ], complete


def _main_commits(
    top: Path, tip: str, since: int, paths: list[str], deadline: float
) -> Iterator[tuple[str, int, Counter[_Line]]]:
    """Each commit of main since *since*, oldest first: its id, time and changed lines.

    A merge shows everything it brought. Ends with an empty id when *deadline* passes.
    """
    argv = safe_git_argv(
        top,
        "--literal-pathspecs",
        "-c",
        "core.quotepath=off",
        "log",
        "--first-parent",
        "-m",
        "--reverse",
        f"--since={since}",
        f"--format={_COMMIT_MARK}%H %ct",
        *_PATCH_FLAGS,
        tip,
        "--",
        *(paths if len(paths) <= _MAX_PATHS else ()),
    )
    with subprocess.Popen(  # noqa: S603 - fixed git argv, no shell
        argv, cwd=top, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        assert proc.stdout is not None  # noqa: S101
        # A silent git cannot be interrupted by reading, so a timer ends it.
        timer = threading.Timer(max(0.0, deadline - time.monotonic()), proc.kill)
        timer.start()
        try:
            commit, at = "", 0
            lines: Counter[_Line] = Counter()
            text = (raw.decode("utf-8", errors="replace") for raw in proc.stdout)
            for item in _patch_lines(text):
                if isinstance(item, str):
                    if commit:
                        yield commit, at, lines
                    commit, _, when = item.partition(" ")
                    at, lines = int(when), Counter()
                else:
                    lines[item] += 1
            if proc.wait() != 0:
                yield "", 0, Counter()
            elif commit:
                yield commit, at, lines
        finally:
            timer.cancel()
            proc.kill()


# -- what threads and sessions changed --------------------------------------

_PATCH_FLAGS = (
    "-p",
    "--unified=0",
    "--no-renames",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)


def _patch_lines(text: Iterable[str]) -> Iterator[_Line | str]:
    """The changed lines of a git patch, and the text of each commit mark between them.

    Lines without a letter or digit are left out: a brace proves nothing.
    """
    old = new = 0
    path = before = ""
    for raw in text:
        if old > 0 or new > 0:
            sign, content = raw[:1], raw[1:].strip()
            if sign == "-":
                old -= 1
            elif sign == "+":
                new -= 1
            else:
                continue  # "\ No newline at end of file"
            if any(char.isalnum() for char in content):
                yield (path, sign, content)
        elif raw.startswith(_COMMIT_MARK):
            yield raw[1:].strip()
        elif raw.startswith("--- "):
            before = raw[4:].strip("\t\r\n")
        elif raw.startswith("+++ "):
            after = raw[4:].strip("\t\r\n")
            path = (before if after == "/dev/null" else after).strip('"')[2:]
        elif (hunk := _HUNK.match(raw)) is not None:
            old, new = (int(count) if count is not None else 1 for count in hunk.groups())


def _count_lines(patch: str, prefix: str = "") -> Counter[_Line]:
    lines = (item for item in _patch_lines(patch.split("\n")) if not isinstance(item, str))
    return Counter((prefix + path, sign, text) for path, sign, text in lines)


@dataclass
class _Threads:
    """What the project's threads and split swarms may have brought to main."""

    candidates: list[_Candidate] = field(default_factory=list)
    #: Threads whose merged pull request is not on this computer yet.
    not_pulled: set[str] = field(default_factory=set)
    #: The title of every thread and swarm.
    titles: dict[str, str] = field(default_factory=dict)
    #: Every line that a landed thread changed.
    lines: set[_Line] = field(default_factory=set)


def _read_threads(root: Path, kept: list[_Landing], on_main: set[str]) -> _Threads:
    from agent_forge.orchestration.super_agent_store import load_super_ledger, resolve_ledger_dir

    found = _Threads()
    if not resolve_ledger_dir(root).is_dir():
        return found
    ledger, _path = load_super_ledger(root)
    counted = {item.id for item in kept}
    parts: set[str] = set()
    for swarm in ledger.list_swarms():
        found.titles[swarm.swarm_id] = swarm.title
        if not swarm.branch:
            continue
        # A split swarm lands as one change: its parts are not counted apart.
        parts.update(member.ticket_id for member in swarm.members)
        merged = tuple(m.merged_revision for m in swarm.members if m.merged_revision)
        if swarm.swarm_id not in counted and merged and len(merged) == len(swarm.members):
            started = _unix(swarm.created_at)
            found.candidates.append(
                _Candidate("thread", swarm.swarm_id, swarm.title, started, merged)
            )
    for ticket in ledger.list_tickets():
        found.titles[ticket.ticket_id] = ticket.title
        if ticket.ticket_id not in parts:
            _read_ticket(root, ticket, found, on_main, counted=ticket.ticket_id in counted)
    return found


def _read_ticket(
    root: Path, ticket: Ticket, found: _Threads, on_main: set[str], *, counted: bool
) -> None:
    from agent_forge.workspace_history.store import MAX_AGE_SECONDS

    if counted:
        # Only its lines still matter, and only while sessions of its time have checkpoints.
        if _unix(ticket.updated_at) > time.time() - MAX_AGE_SECONDS:
            found.lines.update(_ticket_lines(root, ticket))
        return
    meta = ticket.metadata
    status = str(meta.get("integration_status") or "")
    if status == "no_changes":
        return
    revision = str(meta.get("merged_revision") or "")
    if status == "pr_merged" and revision not in on_main:
        found.not_pulled.add(ticket.ticket_id)
    opened = bool(meta.get("pr_url")) and meta.get("pr_state") != "closed"
    lines = _ticket_lines(root, ticket) if status or opened else Counter()
    found.lines.update(lines)
    commits = tuple(sha for sha in (revision, str(meta.get("commit_sha") or "")) if sha)
    found.candidates.append(
        _Candidate(
            "thread", ticket.ticket_id, ticket.title, _unix(ticket.created_at), commits, lines
        )
    )


def _ticket_lines(root: Path, ticket: Ticket) -> Counter[_Line]:
    from agent_forge.orchestration.super_agent_store import ticket_diff_revisions

    revisions = ticket_diff_revisions(root, ticket)
    if revisions is None:
        return Counter()
    return _count_lines(_out(root, "diff", *_PATCH_FLAGS, *revisions, "--"))


def _session_candidates(
    root: Path, store: SessionStore, kept: list[_Landing], by_threads: set[_Line]
) -> list[_Candidate]:
    """The turns of this project's sessions that may be on main."""
    from agent_forge.super_agent.turn_roles import AGENT_ROLE, turn_role
    from agent_forge.workspace_history.session import UNDONE_KEY
    from agent_forge.workspace_history.store import CheckpointError
    from agent_forge.workspace_history.turns import changed_turns

    ids = {summary.id for summary in store.list_sessions(repo_path=root)}
    counted = {turn for item in kept for turn in item.turns}
    prefix = _out(root, "rev-parse", "--show-prefix")
    loaded: dict[str, DevSession | None] = {}
    found: list[_Candidate] = []
    for turn in changed_turns(ids):
        if turn.start.id in counted:
            continue
        if turn.session_id not in loaded:
            loaded[turn.session_id] = _load(store, turn.session_id)
        session = loaded[turn.session_id]
        if session is None or turn.start.id in (session.metadata.get(UNDONE_KEY) or {}):
            continue
        if turn_role(session, turn.start.turn, AGENT_ROLE) != AGENT_ROLE:
            continue  # the Super-Agent only lands what its threads did
        try:
            lines = _count_lines(turn.patch(), prefix)
        except CheckpointError:
            continue
        # A thread applied during the turn is that thread's change, not the session's.
        lines = Counter({line: n for line, n in lines.items() if line not in by_threads})
        if lines:
            found.append(
                _Candidate(
                    "session",
                    session.id,
                    session.title,
                    turn.start.created_at,
                    lines=lines,
                    turn=turn.start.id,
                )
            )
    return found


def _load(store: SessionStore, session_id: str) -> DevSession | None:
    try:
        return store.load(session_id)
    except (OSError, ValueError, KeyError, TypeError):
        return None


# -- the record -------------------------------------------------------------


def _merge_landings(items: list[_Landing]) -> list[_Landing]:
    """One entry per thread, and per session and commit."""
    merged: dict[tuple[str, str], _Landing] = {}
    for item in items:
        key = (item.id, item.commit if item.kind == "session" else "")
        first = merged.setdefault(key, item)
        first.turns = list(dict.fromkeys([*first.turns, *item.turns]))
    return list(merged.values())


def _record_path(root: Path) -> Path:
    from agent_forge.workspace_history.store import CheckpointStore

    return CheckpointStore(root).git_dir / _RECORD_NAME


def _read_record(root: Path) -> list[_Landing]:
    try:
        raw = json.loads(_record_path(root).read_text(encoding="utf-8"))
        return [_Landing(**item) for item in raw["changes"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _write_record(root: Path, landings: list[_Landing]) -> None:
    from agent_forge.agent.persistence import _atomic_write_text, make_private

    path = _record_path(root)
    if not landings and not path.exists():
        return
    try:
        make_private(path.parent)
        text = json.dumps({"version": 1, "changes": [asdict(item) for item in landings]}, indent=1)
        _atomic_write_text(path, text)
    except OSError as exc:  # the count is still right; only its memory is not kept
        _logger.info("merged_changes_not_saved", error=str(exc))


# -- helpers ----------------------------------------------------------------


def _unix(iso: str) -> float:
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return 0.0


def _subjects(root: Path, commits: list[str]) -> dict[str, str]:
    if not commits:
        return {}
    out = _out(root, "log", "--no-walk", "--format=%H %s", *dict.fromkeys(commits))
    return {sha: subject for sha, _, subject in (ln.partition(" ") for ln in out.splitlines())}


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603 - fixed git argv, no shell
        safe_git_argv(root, "-c", "core.quotepath=off", *args),
        cwd=root,
        capture_output=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )


def _out(root: Path, *args: str) -> str:
    """What git printed, or empty when it failed or is missing."""
    try:
        proc = _git(root, *args)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout.decode("utf-8", errors="replace").strip() if proc.returncode == 0 else ""


__all__ = ["MergedChange", "MergedChanges", "merged_changes", "remember_merged_changes"]
