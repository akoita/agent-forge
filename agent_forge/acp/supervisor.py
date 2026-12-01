"""Super-Agent supervisor: a chat session whose tools start and manage threads.

The supervisor is an ordinary ACP session with the ``supervisor`` role. It
uses the session's model and the normal agent loop, but its only tools act on
:class:`~agent_forge.acp.super_threads.ThreadService`. It has no sandbox, never
edits files, and never answers another thread's approval (RFC-006).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_forge.acp.super_threads import ThreadError, ThreadService
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig
from agent_forge.tools.base import Tool, ToolRegistry, ToolResult

SUPERVISOR_ROLE = "supervisor"
"""Session role of the Super-Agent chat."""

AGENT_ROLE = "agent"
"""Session role of an ordinary coding agent chat."""

_MAX_WAIT_SECONDS = 900.0
_DEFAULT_WAIT_SECONDS = 300.0
_TOP_LEVEL_LIMIT = 60

_SUPERVISOR_PROMPT = """\
You are the Super-Agent in Agent Forge Studio. You talk with the user and get \
coding work done by running threads. A thread is an isolated worker agent that \
works in its own git worktree of the user's repository, runs the configured \
checks, and then merges its changes into the user's current branch. Asking for \
work on the code base means asking for it in the code base, so a finished thread \
merges on its own unless the user turned that off in the thread settings. Its \
diff and conversation stay in the thread afterwards.

You cannot read files, edit files, or run commands yourself. Your tools only \
start, read, steer, stop, and integrate threads.

## How to work
- Answer questions and small talk directly. Do not start a thread just to answer.
- For a change request, start one thread per independent piece of work, \
usually one to three. Give each a short title and complete instructions. The \
worker sees only its instructions and the repository, never this chat, so \
include every detail it needs: files, behavior, and how to check it.
- Use kind "research" or "review" for work that must not change files.
- After starting threads, say in one sentence what you started. Studio shows \
each thread's live status under your reply and announces when it finishes, so \
never ask the user to tell you when to check. If the user asks for the outcome, \
call wait_for_threads, then read_thread for each finished thread, and report \
what changed, whether checks passed, whether it merged, and what needs the user.
- Steer a thread with message_thread. Stop it with cancel_thread when the user \
asks or it is clearly off track.
- When a thread is ready but did not merge on its own, integrate it with \
integrate_thread, unless the user asked to hold it.
- A thread with status needs_you waits for the user's own approval in the \
Threads list. You cannot approve it; tell the user.
- When integrate_thread says the merge is blocked by the user's own uncommitted \
changes, explain that plainly. The thread's work is kept; Studio offers to stash \
their changes, integrate, and restore them.
- Keep replies short and plain. Name threads by their title only. Never show \
thread ids to the user; they are for your tool calls.

## Workspace
Repository: {root}
Top-level entries: {entries}
"""


def build_supervisor_prompt(root: str | Path) -> str:
    """Render the supervisor system prompt for the workspace at *root*."""
    path = Path(root)
    try:
        names = sorted(
            entry.name + ("/" if entry.is_dir() else "")
            for entry in path.iterdir()
            if not entry.name.startswith(".")
        )
    except OSError:
        names = []
    shown = ", ".join(names[:_TOP_LEVEL_LIMIT]) or "(empty)"
    if len(names) > _TOP_LEVEL_LIMIT:
        shown += f", and {len(names) - _TOP_LEVEL_LIMIT} more"
    return _SUPERVISOR_PROMPT.format(root=path.name or str(path), entries=shown)


class NullSandbox(Sandbox):
    """Sandbox for a session that runs no commands: every call is refused."""

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Do nothing: the supervisor needs no container."""

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:  # noqa: ARG002
        """Refuse: the supervisor runs no commands."""
        return ExecResult(exit_code=1, stdout="", stderr="The Super-Agent runs no commands.")

    async def read_file(self, path: str) -> str:
        """Refuse: the supervisor reads no files."""
        raise FileNotFoundError(path)

    async def write_file(self, path: str, content: str) -> None:  # noqa: ARG002
        """Refuse: the supervisor writes no files."""
        msg = "The Super-Agent cannot write files."
        raise PermissionError(msg)

    async def stop(self) -> None:
        """Do nothing."""

    async def is_alive(self) -> bool:
        """Always alive, since there is nothing to stop."""
        return True


def null_sandbox_factory(_config: SandboxConfig) -> Sandbox:
    """Return a :class:`NullSandbox` for the run executor."""
    return NullSandbox()


def _thread_line(item: dict[str, Any]) -> str:
    parts = [f"`{item['id']}`", item["status"], item["title"]]
    if item.get("unchecked"):
        parts.append("unchecked (no check command)")
    if item.get("current_step"):
        parts.append(f"now: {item['current_step']}")
    if item.get("detail") and item["status"] not in ("running", "queued"):
        parts.append(item["detail"])
    return " | ".join(parts)


Action = Callable[[dict[str, Any]], Awaitable[str]]


class _ThreadTool(Tool):
    """One supervisor tool backed by a coroutine over :class:`ThreadService`."""

    def __init__(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any],
        action: Action,
        *,
        side_effecting: bool = False,
        requires_approval: bool = False,
        summary: Callable[[dict[str, Any]], str] | None = None,
    ) -> None:
        self._name = name
        self._description = description
        self._parameters = parameters
        self._action = action
        self._side_effecting = side_effecting
        self._requires_approval = requires_approval
        self._summary = summary

    @property
    def name(self) -> str:
        """Tool name."""
        return self._name

    @property
    def description(self) -> str:
        """Tool description for the model."""
        return self._description

    @property
    def parameters(self) -> dict[str, Any]:
        """JSON Schema of the arguments."""
        return self._parameters

    @property
    def side_effecting(self) -> bool:
        """Whether the tool changes threads."""
        return self._side_effecting

    @property
    def requires_approval(self) -> bool:
        """Whether the user approves each call."""
        return self._requires_approval

    @property
    def approval_category(self) -> str:
        """Approval category shown to the user."""
        return "thread_integration"

    def approval_summary(self, arguments: dict[str, Any]) -> str:
        """Readable approval prompt."""
        if self._summary is not None:
            return self._summary(arguments)
        return super().approval_summary(arguments)

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:  # noqa: ARG002
        """Run the action and turn thread errors into tool errors."""
        try:
            return ToolResult(output=await self._action(arguments))
        except ThreadError as exc:
            return ToolResult(output="", error=str(exc), exit_code=1)


def _str_arg(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    return value.strip() if isinstance(value, str) else ""


_ID_PARAM = {"type": "string", "description": "Thread id, for example tkt-1a2b3c4d5e."}


@dataclass
class _Actions:
    """The supervisor tools' actions over one workspace."""

    service: ThreadService
    workspace: Path
    provider: str | None
    model: str | None

    async def start(self, args: dict[str, Any]) -> str:
        scope = args.get("scope")
        item = await self.service.start_thread(
            self.workspace,
            title=_str_arg(args, "title"),
            instructions=_str_arg(args, "instructions"),
            kind=_str_arg(args, "kind") or "implement",
            scope=scope if isinstance(scope, list) else None,
            provider=self.provider,
            model=self.model,
        )
        return f"Started thread: {_thread_line(item)}"

    async def list(self, _args: dict[str, Any]) -> str:
        threads = self.service.list_threads(self.workspace)
        if not threads:
            return "No threads yet."
        counts = self.service.counts(threads)
        head = ", ".join(f"{n} {status}" for status, n in sorted(counts.items()))
        rows = [_thread_line(t) for t in threads[:30]]
        return "\n".join([f"{len(threads)} threads ({head}):", *rows])

    async def read(self, args: dict[str, Any]) -> str:
        item = self.service.detail(self.workspace, _str_arg(args, "thread_id"))
        lines = [_thread_line(item), "", "Goal:", item["goal"]]
        if item["follow_ups"]:
            lines += ["", "Follow-ups:", *[f"- {n}" for n in item["follow_ups"]]]
        if item["verification_summary"]:
            lines += ["", f"Checks: {item['verification_summary']}"]
        steps = [a["text"] for a in item["activity"] if a["kind"] != "state"][-12:]
        if steps:
            lines += ["", "Recent steps:", *[f"- {s}" for s in steps]]
        replies = [c["text"] for c in item["conversation"] if c["role"] == "assistant"]
        if replies:
            lines += ["", "Worker's last message:", replies[-1][:2000]]
        return "\n".join(lines)

    async def wait(self, args: dict[str, Any]) -> str:
        ids = args.get("thread_ids")
        raw_timeout = args.get("timeout_seconds")
        timeout = (
            float(raw_timeout)
            if isinstance(raw_timeout, int | float) and raw_timeout > 0
            else _DEFAULT_WAIT_SECONDS
        )
        threads = await self.service.wait(
            self.workspace,
            ticket_ids=[str(i) for i in ids] if isinstance(ids, list) else None,
            timeout_seconds=min(timeout, _MAX_WAIT_SECONDS),
        )
        if not threads:
            return "No threads to wait for."
        still = [t for t in threads if t["status"] in ("queued", "running", "checking")]
        head = "Some threads are still running." if still else "These threads have stopped."
        return "\n".join([head, *map(_thread_line, threads)])

    async def message(self, args: dict[str, Any]) -> str:
        item = await self.service.message_thread(
            self.workspace,
            _str_arg(args, "thread_id"),
            _str_arg(args, "message"),
            by_user=False,
        )
        outcome = {
            "queued": "Queued; the thread gets it when its current attempt ends.",
            "rerun": "The thread runs again with this instruction.",
            "new_thread": "That thread had ended, so a follow-up thread started.",
            "held": "Saved. The thread still waits for the user's approval.",
        }.get(item.get("outcome", ""), "Sent.")
        return f"{outcome}\n{_thread_line(item)}"

    async def cancel(self, args: dict[str, Any]) -> str:
        item = await self.service.cancel_thread(self.workspace, _str_arg(args, "thread_id"))
        return f"Cancelled: {_thread_line(item)}"

    async def integrate(self, args: dict[str, Any]) -> str:
        item = await self.service.integrate_thread(self.workspace, _str_arg(args, "thread_id"))
        blocked = item.get("integration")
        if blocked and blocked.get("status") != "restore":
            return (
                f"Not merged yet: {blocked.get('detail', '')}\n"
                "The thread is still ready and its work is kept. Tell the user what blocks "
                "the merge. In Studio they can open the thread and choose to stash their "
                "changes and integrate.\n"
                f"{_thread_line(item)}"
            )
        if blocked:
            note = blocked.get("detail", "")
            return f"Merged, with a note for the user: {note}\n{_thread_line(item)}"
        return f"Integration result: {_thread_line(item)}"


def create_supervisor_registry(
    service: ThreadService,
    root: str | Path,
    *,
    provider: str | None = None,
    model: str | None = None,
) -> ToolRegistry:
    """Build the supervisor's tools for the workspace at *root*.

    Args:
        service: Thread service shared with Studio's REST routes.
        root: Workspace root the threads run against.
        provider: Provider for new threads' workers, by default the session's.
        model: Model for new threads' workers, by default the session's.
    """
    acts = _Actions(service, Path(root).resolve(), provider, model)
    registry = ToolRegistry()
    registry.register(
        _ThreadTool(
            "start_thread",
            "Start a thread: an isolated worker agent that does one piece of coding work in "
            "its own git worktree, then runs the checks. Returns at once; the thread runs in "
            "the background.",
            {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short title, under 60 characters."},
                    "instructions": {
                        "type": "string",
                        "description": "Complete, self-contained instructions for the worker.",
                    },
                    "kind": {
                        "type": "string",
                        "enum": ["implement", "fix", "test", "research", "review"],
                        "description": "research and review never change files.",
                    },
                    "scope": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional repo-relative globs the thread owns.",
                    },
                },
                "required": ["title", "instructions"],
            },
            acts.start,
            side_effecting=True,
        )
    )
    registry.register(
        _ThreadTool(
            "list_threads",
            "List the workspace's threads with status, current step, and outcome.",
            {"type": "object", "properties": {}},
            acts.list,
        )
    )
    registry.register(
        _ThreadTool(
            "read_thread",
            "Read one thread: goal, follow-ups, check result, recent steps, and the "
            "worker's last message.",
            {"type": "object", "properties": {"thread_id": _ID_PARAM}, "required": ["thread_id"]},
            acts.read,
        )
    )
    registry.register(
        _ThreadTool(
            "wait_for_threads",
            "Wait until the given threads (default: all running ones) stop, or the timeout "
            "passes. Use it when the user wants results in this turn.",
            {
                "type": "object",
                "properties": {
                    "thread_ids": {"type": "array", "items": {"type": "string"}},
                    "timeout_seconds": {
                        "type": "number",
                        "description": f"Default {_DEFAULT_WAIT_SECONDS:.0f}, at most "
                        f"{_MAX_WAIT_SECONDS:.0f}.",
                    },
                },
            },
            acts.wait,
        )
    )
    registry.register(
        _ThreadTool(
            "message_thread",
            "Send a follow-up instruction to a thread. A finished thread runs again with "
            "it; a running one gets it after its current attempt; an ended one continues "
            "in a new thread.",
            {
                "type": "object",
                "properties": {"thread_id": _ID_PARAM, "message": {"type": "string"}},
                "required": ["thread_id", "message"],
            },
            acts.message,
            side_effecting=True,
        )
    )
    registry.register(
        _ThreadTool(
            "cancel_thread",
            "Stop a thread and discard its work.",
            {"type": "object", "properties": {"thread_id": _ID_PARAM}, "required": ["thread_id"]},
            acts.cancel,
            side_effecting=True,
        )
    )
    registry.register(
        _ThreadTool(
            "integrate_thread",
            "Merge a ready thread's changes into the user's current branch. Threads "
            "usually merge on their own; use this for one that is ready but did not.",
            {"type": "object", "properties": {"thread_id": _ID_PARAM}, "required": ["thread_id"]},
            acts.integrate,
            side_effecting=True,
        )
    )
    return registry


__all__ = [
    "AGENT_ROLE",
    "SUPERVISOR_ROLE",
    "NullSandbox",
    "build_supervisor_prompt",
    "create_supervisor_registry",
    "null_sandbox_factory",
]
