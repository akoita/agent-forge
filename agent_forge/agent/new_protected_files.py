"""Ask before editor settings, hooks and plugins that a command created stay in a project.

The answer is the one ``write_file`` would get for the same path: at Full
access the files stay and are listed, otherwise they are moved out first and a
person decides. With nobody to ask they stay out, the run goes on and the
result lists them. Every interface gets this from the agent loop.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agent_forge import held_files, protected_files
from agent_forge.agent.approvals import (
    KEEP_NEW_FILES,
    PROTECTED_WRITE_CATEGORY,
    ApprovalRequest,
    protected_write_paths,
)
from agent_forge.agent.loop_journal import _emit
from agent_forge.observability import get_logger
from agent_forge.orchestration.events import EventType

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.journal import JournalEntry, RunJournal
    from agent_forge.agent.models import AgentRun
    from agent_forge.held_files import HeldFiles
    from agent_forge.orchestration.events import EventBus
    from agent_forge.protected_files import Found, ProjectWatch
    from agent_forge.sandbox.base import Sandbox
    from agent_forge.tools.base import ToolResult

logger = get_logger("protected_files")

_FILE_TOOLS = frozenset({"write_file", "edit_file", "apply_patch"})
_LISTED_PATHS = 50

#: After this many "Leave them out" answers in a run, new files are held without a question.
MAX_LEFT_OUT = 3

_REASON = (
    "A command left files that your editor, git or Agent Forge can run on your machine. "
    "They are outside the project until you decide. If you leave them out, you can still "
    "keep or remove them later."
)


_SINCE_LAST_TURN = "Found since the last turn. It may be yours. "


def _question(arguments: dict[str, Any], *, since_last_turn: bool = False) -> ApprovalRequest:
    return ApprovalRequest(
        tool_name=KEEP_NEW_FILES,
        arguments=arguments,
        category=PROTECTED_WRITE_CATEGORY,
        reason=_SINCE_LAST_TURN + _REASON if since_last_turn else _REASON,
        rule="new files in .git, editor settings, hooks, plugins or your own protected paths",
    )


def question_lines(arguments: dict[str, Any]) -> list[str]:
    """The files a :data:`KEEP_NEW_FILES` request is about, for a terminal.

    Every line of content is behind a bar, so none can pass for the question.
    """
    from agent_forge.visible_text import one_line, quoted_lines

    content = arguments.get("content")
    shown: dict[str, Any] = content if isinstance(content, dict) else {}
    lines: list[str] = []
    if created_by := str(arguments.get("created_by") or ""):
        lines += ["Found after:", *quoted_lines(created_by)]
    for path in arguments.get("paths") or []:
        lines.append(one_line(str(path)))
        if path in shown:
            lines += quoted_lines(str(shown[path]))
    lines += [f"Not shown: {one_line(str(item))}" for item in arguments.get("not_shown") or []]
    return lines


def _origin(tool_name: str, arguments: dict[str, Any]) -> str:
    command = arguments.get("command")
    if isinstance(command, str) and command.strip():
        return command
    typed = arguments.get("input")
    return f"{tool_name}: {typed}" if isinstance(typed, str) and typed.strip() else tool_name


def _held_record(held: HeldFiles) -> dict[str, Any]:
    paths = held.paths
    return {
        "id": held.id,
        "paths": paths[:_LISTED_PATHS],
        "count": len(paths),
        "left_in": held.left_in,
        "repository": held.has_repository,
    }


class ProtectedFilesGuard:
    """Compares the protected paths during one run, and asks about new files."""

    def __init__(
        self,
        run: AgentRun,
        sandbox: Sandbox,
        gate: ApprovalGate | None,
        journal: RunJournal,
        event_bus: EventBus | None,
    ) -> None:
        self._run = run
        self._sandbox = sandbox
        self._gate = gate
        self._journal = journal
        self._bus = event_bus
        self._extra = tuple(run.config.guarded_paths)
        self._watch: ProjectWatch | None = None
        self._reported: set[str] = set()
        self._ran = False
        self._warned: set[str] = set()
        self._left_out = 0

    def _hold(self) -> bool:
        """Whether new files leave the project: always, unless a rule allows the write."""
        if self._gate is None:
            return False
        decision = self._gate.settled(_question({}))
        return decision is None or not decision.approved

    def _mounts(self) -> dict[str, Any]:
        """Which sandbox runs the commands, and what it lets none of them write."""
        read_only: Any = getattr(self._sandbox, "read_only_paths", frozenset())
        known = read_only if read_only is None or isinstance(read_only, frozenset) else frozenset()
        return {"sandbox": id(self._sandbox), "read_only": known}

    async def begin(self) -> None:
        """Take the first picture, or look at what a command left since the last turn."""
        host = getattr(self._sandbox, "host_workspace_path", None)
        root = host if isinstance(host, str) and host else self._run.repo_path
        self._watch = await asyncio.to_thread(protected_files.watch, root, self._extra)
        if self._watch is None:
            return
        waiting = await asyncio.to_thread(held_files.list_held, self._watch.root)
        if waiting:
            # Files held earlier are listed until the user keeps or removes them.
            self._record({"held": [_held_record(held) for held in waiting]})
        found = await asyncio.to_thread(
            self._watch.begin, self._extra, hold=self._hold(), **self._mounts()
        )
        await self._settle(found, ask=True, since_last_turn=True)

    def before(self, tool_name: str) -> None:
        """Note that a tool starts, so a cancelled command counts as one that ran."""
        self._ran = self._ran or tool_name not in _FILE_TOOLS

    async def after(
        self, tool_name: str, arguments: dict[str, Any], result: ToolResult, *, ask: bool = True
    ) -> ToolResult:
        """Compare after a tool ran, and tell the model what was moved out.

        After the user pressed Stop (*ask* false), new files are held without a question.
        """
        if self._watch is None:
            return result
        file_tool = tool_name in _FILE_TOOLS
        # The user was asked about these paths before the tool ran.
        accepted = protected_write_paths(tool_name, arguments) if file_tool else []
        found = await asyncio.to_thread(
            self._watch.check,
            hold=self._hold(),
            accepted=accepted,
            run_id=self._run.id,
            origin=_origin(tool_name, arguments),
            **self._mounts(),
        )
        note = await self._settle(found, ask=ask)
        return replace(result, output=f"{result.output}\n{note}".strip()) if note else result

    async def finish(self, *, ask: bool) -> None:
        """Compare at the end of the run, and once more when its sandbox stops."""
        watch = self._watch
        if watch is None:
            return
        self._watch = None
        key = id(self._sandbox)
        may_run = await self._may_run(watch.could_run(key))
        try:
            found = await asyncio.to_thread(
                watch.check,
                hold=self._hold(),
                run_id=self._run.id,
                origin="the end of the turn",
                **self._mounts(),
            )
            await self._settle(found, ask=ask)
        finally:
            watch.end(key, may_run=may_run)
        if may_run:

            def _stopped() -> None:
                self._list(watch.stopped(key, hold=self._hold()))

            protected_files.when_stopped(self._sandbox, _stopped)

    async def _may_run(self, could_before: bool) -> bool:
        """Whether a command could still run in the sandbox after this turn.

        What cannot be found out counts as yes.
        """
        if not self._ran and not could_before:
            return False
        try:
            if any(item.running is not False for item in await self._sandbox.list_sessions()):
                return True
            return await self._sandbox.commands_left() is not False
        except Exception:  # noqa: BLE001 - whatever failed, a command may still run
            return True

    def _record(self, data: dict[str, Any]) -> None:
        if any(data.values()):
            self._journal.append("protected_files", data, iteration=self._run.iterations)

    def _list(self, found: Found, *, kept: list[str] | None = None) -> None:
        """Write what was found to the journal, which every receipt is made from."""
        changed = [path for path in found.changed if path not in self._reported]
        self._reported.update(changed)
        self._record(
            {
                "changed": changed[:_LISTED_PATHS],
                "kept": (kept or [])[:_LISTED_PATHS],
                "held": [_held_record(found.held)] if found.held and kept is None else [],
                "stuck": found.stuck[:_LISTED_PATHS],
                "hidden": found.hidden[:_LISTED_PATHS],
            }
        )

    async def _settle(
        self,
        found: Found,
        *,
        ask: bool,
        since_last_turn: bool = False,
    ) -> str:
        """Ask about held files and record the outcome; returns a note for the model."""
        kept: list[str] | None = None
        try:
            if found.held is not None and ask and not found.held.left_in:
                kept = await self._ask(found.held, since_last_turn=since_last_turn)
        finally:
            # Also when the user presses Stop while the question is open.
            self._list(found, kept=kept)
        notes: list[str] = []
        if found.held is not None and kept is None:
            notes.append(
                f"{_names(found.held.paths)}: moved out of the project, because an editor, git "
                "or Agent Forge could run them and the user has not agreed to keep them. Do "
                "not create them again. Say in your answer that they are held."
            )
        if stuck := await self._warn(found.stuck):
            notes.append(
                f"{_names(stuck)}: could not be moved out, or put back as before. Tell the user."
            )
        return "\n".join(f"[Agent Forge] {note}" for note in notes)

    async def _warn(self, stuck: list[str]) -> list[str]:
        """Tell the user at once about files that stay in the project; returns the new ones."""
        new = [path for path in stuck if path not in self._warned]
        if new:
            self._warned.update(new)
            text = (
                f"Look at {_names(new)} before you use this project in an editor or with git. "
                "A command left files there that they can run, and Agent Forge could not move "
                "them out, or could not put the earlier version back."
            )
            logger.warning("protected_files_stuck", paths=new[:_LISTED_PATHS])
            data: dict[str, object] = {"paths": new[:_LISTED_PATHS], "text": text}
            await _emit(self._bus, EventType.PROTECTED_FILES_STUCK, self._run.id, data)
        return new

    async def _ask(self, held: HeldFiles, *, since_last_turn: bool) -> list[str] | None:
        """The paths the user keeps, or ``None`` when the files stay held.

        Each question is one more chance to agree by mistake, so they end after
        :data:`MAX_LEFT_OUT` refusals. An answer to keep does not start the count over.
        """
        if self._gate is None or self._left_out >= MAX_LEFT_OUT:
            return None
        shown = await asyncio.to_thread(held_files.describe, held)
        request = _question(shown, since_last_turn=since_last_turn)
        decision = await self._gate.decide(request)
        facts = {
            "tool_name": request.tool_name,
            "category": request.category,
            "iteration": self._run.iterations,
        }
        await _emit(
            self._bus,
            EventType.APPROVAL_REQUESTED,
            self._run.id,
            {**facts, "reason": request.reason},
        )
        await _emit(
            self._bus,
            EventType.APPROVAL_DECIDED,
            self._run.id,
            {
                **facts,
                "approved": decision.approved,
                "decided_by": decision.decided_by,
                "reason": decision.reason,
            },
        )
        if not decision.approved:
            self._left_out += decision.decided_by == "human"
            return None
        try:
            return await asyncio.to_thread(protected_files.answer, held, keep=True)
        except (held_files.HeldFilesError, OSError) as exc:
            logger.warning("held_files_not_put_back", held=held.id, error=str(exc))
            return None


def _names(paths: list[str]) -> str:
    from agent_forge.visible_text import one_line

    more = f" and {len(paths) - 10} more" if len(paths) > 10 else ""
    return ", ".join(one_line(path) for path in paths[:10]) + more


def protected_files_summary(entries: Iterable[JournalEntry]) -> dict[str, Any]:
    """What a run's journal says about protected files, for its receipt.

    Keys: ``changed`` (in the project, with those the user kept), ``held``
    (one item per group, with its ``id`` and ``paths``), ``stuck`` and
    ``hidden``.
    """
    out: dict[str, list[Any]] = {"changed": [], "held": [], "stuck": [], "hidden": []}
    for entry in entries:
        if entry.kind != "protected_files":
            continue
        moved = [p for item in entry.data.get("held") or [] for p in item.get("paths") or []]
        # A later try can still move out, or keep, what was stuck before.
        for path in (*moved, *(entry.data.get("kept") or [])):
            out["stuck"] = [p for p in out["stuck"] if not f"{path}/".startswith(f"{p}/")]
        for source, target in (
            ("changed", "changed"),
            ("kept", "changed"),
            ("stuck", "stuck"),
            ("hidden", "hidden"),
        ):
            out[target] += [p for p in entry.data.get(source) or [] if p not in out[target]]
        known = {item["id"] for item in out["held"]}
        out["held"] += [i for i in entry.data.get("held") or [] if i.get("id") not in known]
    return out


def run_protected_files(run_id: str) -> dict[str, Any]:
    """:func:`protected_files_summary` of a recorded run; empty when it left no journal."""
    from agent_forge.agent.journal import RunJournal

    try:
        return protected_files_summary(RunJournal(run_id).load())
    except (OSError, ValueError):
        return {}


def protected_lines(
    summary: dict[str, Any], *, code: Callable[[str], str] | None = None
) -> list[str]:
    """What a person should know about protected files, one sentence per line.

    Args:
        summary: From :func:`protected_files_summary`.
        code: Formats a path; by default it is made visible on one line.
    """
    from agent_forge.visible_text import one_line

    show = code or one_line
    lines: list[str] = []
    for item in summary.get("held") or []:
        paths = [show(str(path)) for path in item["paths"]]
        more = item["count"] - len(paths)
        listed = ", ".join(paths) + (f" and {more} more" if more > 0 else "")
        lines.append(
            f"Held outside the project: {listed}. Run {show('agent-forge held')} to keep "
            f"or remove them ({item['id']})."
        )
    for key, text in (
        ("stuck", "Look at these yourself. They could not be moved out, or put back as they were"),
        ("changed", "Your editor, git or Agent Forge can run these, and they changed"),
        ("hidden", "New hidden files or folders"),
    ):
        if summary.get(key):
            lines.append(f"{text}: {', '.join(show(str(path)) for path in summary[key])}.")
    return lines


__all__ = [
    "ProtectedFilesGuard",
    "protected_files_summary",
    "protected_lines",
    "question_lines",
    "run_protected_files",
]
