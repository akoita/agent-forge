"""Human-in-the-loop approval gates for destructive tool operations."""

from __future__ import annotations

import fnmatch
import posixpath
import re
import shlex
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from agent_forge.agent.memory import DEFAULT_MEMORY_PATH
from agent_forge.observability import get_logger
from agent_forge.outside_text import outside_text_was_read
from agent_forge.sandbox.base import protected_workspace_path
from agent_forge.shell_reading import Reading, read
from agent_forge.typed_input import typed
from agent_forge.workspace_root import relative_to_root

if TYPE_CHECKING:
    from agent_forge.agent.journal import RunJournal
    from agent_forge.agent.private_details import PrivateDetail

VALID_APPROVAL_MODES = frozenset({"auto", "prompt", "deny"})
_APPROVAL_STRICTNESS: dict[str, int] = {"auto": 0, "prompt": 1, "deny": 2}
_MUTATING_MCP_NAME_RE = re.compile(
    r"(?:^|_)(?:write|edit|delete|remove|create|update|put|post|patch|"
    r"push|merge|exec|run|shell|drop|destroy|send|close|archive|move|mkdir)(?:_|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ApprovalRequest:
    """Description of a destructive tool call awaiting an approval decision."""

    tool_name: str
    arguments: dict[str, Any]
    category: str
    reason: str
    #: The policy rule that matched, in words a user can check.
    rule: str = ""
    #: Private details in text that would leave the computer, for the user to see.
    private_details: tuple[PrivateDetail, ...] = ()
    #: Other kinds of action the same call does. An earlier "always allow" must
    #: cover these too.
    also_categories: tuple[str, ...] = ()

    @property
    def categories(self) -> frozenset[str]:
        """Every kind of action the call does."""
        return frozenset((self.category, *self.also_categories))


@dataclass(frozen=True)
class ApprovalDecision:
    """Result of evaluating an approval gate for a destructive operation."""

    approved: bool
    decided_by: str
    reason: str = ""
    #: The callback said yes by a rule or an earlier answer, without asking anyone.
    by_rule: bool = False


ApprovalCallback = Callable[[ApprovalRequest], Awaitable[bool]]

#: Filled by a callback that allowed a request without putting it to anyone.
_unasked: ContextVar[list[bool] | None] = ContextVar("agent_forge_unasked", default=None)


def note_allowed_without_asking() -> None:
    """Tell the gate that the callback answers by a rule, not by asking a person."""
    notes = _unasked.get()
    if notes is not None:
        notes.append(True)


# Irreversible categories come first: a rule may allow a reversible one without
# asking, so "rm x && git push --force" must classify as the force push (#754).
_SHELL_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "git_force_push",
        re.compile(r"\bgit\s+push\b.*(?:--force(?:-with-lease)?|\s-f(?:\s|$))"),
        "Shell command performs a force push.",
    ),
    (
        "git_reset_hard",
        re.compile(r"\bgit\s+reset\s+--hard\b"),
        "Shell command runs 'git reset --hard'.",
    ),
    (
        "git_branch_delete",
        re.compile(r"\bgit\s+branch\s+-D\b"),
        "Shell command force-deletes a git branch via 'git branch -D'.",
    ),
    (
        "git_clean",
        re.compile(r"\bgit\s+clean\b.*-[a-zA-Z]*f"),
        "Shell command removes untracked files via 'git clean'.",
    ),
    (
        "git_discard_changes",
        re.compile(r"\bgit\s+(?:checkout\s+--\s|restore\b)"),
        "Shell command discards working-tree changes.",
    ),
    ("file_deletion", re.compile(r"\brm\s+"), "Shell command deletes files via 'rm'."),
)


logger = get_logger("approvals")

#: Category for writes to folders that git or an editor executes from later.
PROTECTED_WRITE_CATEGORY = "protected_path_write"

#: ``tool_name`` of the question about new protected files that a command left.
KEEP_NEW_FILES = "keep_new_files"
#: Typed input that edits its own line, so the command cannot be read.
UNREADABLE_INPUT_CATEGORY = "shell_input_unreadable"
#: A command whose program, or an argument that decides what it does, is only
#: known when it runs.
UNREADABLE_COMMAND_CATEGORY = "shell_command_unreadable"
#: The kinds of shell actions, strictest first. The request takes the first one a
#: line holds. Those a checkpoint can undo come last, so that no access level
#: allows a line for its mildest action.
_SHELL_STRICTEST = (
    PROTECTED_WRITE_CATEGORY,
    "git_force_push",
    UNREADABLE_COMMAND_CATEGORY,
    "git_reset_hard",
    "git_branch_delete",
    "git_clean",
    "git_discard_changes",
    "file_deletion",
)
#: How much of a typed line an approval request shows.
_SHOWN_LINE_CHARS = 500

#: Any call that could change something while the session is in a read-only mode.
READ_ONLY_CATEGORY = "read_only_mode"

#: A change in a service the user connected, such as posting an issue (RFC 012).
CONNECTION_CHANGE_CATEGORY = "connection_change"

#: ``decided_by`` of a change the user allowed when starting the run (RFC 012).
ALLOW_CHANGE_DECIDER = "policy:allow_change"

#: Landing a worker's change in the user's own files, branch or remote.
LANDING_CATEGORY = "thread_landing"

#: Workspace folders whose contents git or an editor can run on the host
#: (hooks, ``core.hooksPath``, folder-open tasks). The sandbox mounts the
#: existing ones read-only; this catches writes that would create them.
_PROTECTED_DIRS: tuple[str, ...] = (".git", ".vscode", ".idea")

#: Shell commands that name an editor folder, or a project's hooks or plugins.
#: ``.git/hooks`` and ``.git/config`` always exist in a repository, so their
#: read-only mounts already stop writes.
_PROTECTED_SHELL_RE = re.compile(
    r"(?:^|[\s'\"=/])(?:\.vscode|\.idea|\.agent-forge/(?:hooks\.json|plugins)|\.agents/plugins)"
    r"(?:/|\s|$|['\"])",
    re.IGNORECASE,
)


def journal_allowed_change(
    journal: RunJournal, request: ApprovalRequest, decision: ApprovalDecision, iteration: int
) -> None:
    """Record a change that went ahead because the user allowed its tool for the run.

    Nobody saw this one before it happened, so the journal says why it did.
    """
    if decision.decided_by == ALLOW_CHANGE_DECIDER:
        journal.append(
            "change_allowed_for_run",
            {"tool_name": request.tool_name, "arguments": request.arguments},
            iteration=iteration,
        )


def protected_workspace_dir(path: str) -> str:
    """The protected folder *path* falls in, relative to the workspace root, or ``""``."""
    rel = str(path).strip()
    if rel.startswith("/"):
        rel = relative_to_root(rel) or rel
    rel = posixpath.normpath(rel.lstrip("/") or ".")
    top = rel.split("/", 1)[0].lower()
    return top if top in _PROTECTED_DIRS else protected_workspace_path(rel)


def _written_paths(tool_name: str, arguments: dict[str, Any]) -> list[str]:
    if tool_name in ("write_file", "edit_file"):
        return [str(arguments.get("path", ""))]
    if tool_name == "apply_patch" and isinstance(arguments.get("operations"), list):
        return [str(op.get("path", "")) for op in arguments["operations"] if isinstance(op, dict)]
    return []


def protected_write_paths(tool_name: str, arguments: dict[str, Any]) -> list[str]:
    """The protected files a file tool writes, relative to the workspace root."""
    paths: list[str] = []
    for path in _written_paths(tool_name, arguments):
        if protected_workspace_dir(path):
            rel = relative_to_root(path) if path.strip().startswith("/") else path
            paths.append(posixpath.normpath((rel or path).strip().lstrip("/")))
    return paths


def _classify_protected_write(tool_name: str, arguments: dict[str, Any]) -> ApprovalRequest | None:
    paths = _written_paths(tool_name, arguments)
    hits = sorted({d for d in (protected_workspace_dir(p) for p in paths) if d})
    if not hits:
        return None
    return ApprovalRequest(
        tool_name=tool_name,
        arguments=arguments,
        category=PROTECTED_WRITE_CATEGORY,
        reason=(
            f"Writes into {', '.join(hits)}: git, your editor or Agent Forge can run "
            "files there on your machine."
        ),
        rule=f"{tool_name} into .git, editor settings, hooks or plugins",
    )


def _classify_notes_write(tool_name: str, arguments: dict[str, Any]) -> ApprovalRequest | None:
    """Ask before a file tool changes the project's notes, which later chats follow."""
    paths = [posixpath.normpath(path).lower() for path in _written_paths(tool_name, arguments)]
    if not any(f"/{path}".endswith(f"/{DEFAULT_MEMORY_PATH}") for path in paths):
        return None
    return ApprovalRequest(
        tool_name=tool_name,
        arguments=arguments,
        category=PROTECTED_WRITE_CATEGORY,
        reason="Changes the project's notes, which every later chat follows.",
        rule=f"{tool_name} on the project's notes",
    )


def _classify_apply_patch(arguments: dict[str, Any]) -> ApprovalRequest | None:
    operations = arguments.get("operations")
    if not isinstance(operations, list):
        return None
    deleted_paths = [
        str(op.get("path", "<unknown>"))
        for op in operations
        if isinstance(op, dict) and op.get("action") == "delete"
    ]
    if not deleted_paths:
        return None
    return ApprovalRequest(
        tool_name="apply_patch",
        arguments=arguments,
        category="file_deletion",
        reason=f"Patch deletes files: {', '.join(deleted_paths)}",
        rule="apply_patch with a delete operation",
    )


#: ``git push``, with the options that may come before the subcommand.
_PLAIN_PUSH_RE = re.compile(r"\bgit(?:\s+(?:-[cC]\s+\S+|--?[A-Za-z][\w-]*(?:=\S+)?))*\s+push\b")


def _classify_shell_command(
    tool_name: str, arguments: dict[str, Any], *, parse: bool = True, unreadable: bool = True
) -> ApprovalRequest | None:
    """Judge a command line by its text and, when *parse* is true, by its parse tree.

    Every action found is in the request: the strictest as its category, the others
    in ``also_categories``. *unreadable* false leaves that kind out.
    """
    command = str(arguments.get("command", ""))
    reading = read(command) if parse else Reading()
    requests = {
        category: _shell_request(tool_name, arguments, category, pattern, reason)
        for category, pattern, reason in _SHELL_PATTERNS
        if pattern.search(command)
    }
    for category, _, reason in _SHELL_PATTERNS:
        if category in reading.kinds and category not in requests:
            requests[category] = ApprovalRequest(
                tool_name=tool_name,
                arguments=arguments,
                category=category,
                reason=reason,
                rule=f"{tool_name} command read by the shell parser as {category}",
            )
    if reading.unreadable and unreadable:
        requests[UNREADABLE_COMMAND_CATEGORY] = ApprovalRequest(
            tool_name=tool_name,
            arguments=arguments,
            category=UNREADABLE_COMMAND_CATEGORY,
            reason=f"What this command runs cannot be told beforehand: {reading.unreadable}.",
            rule=f"{tool_name} command the shell parser cannot read",
        )
    if _PROTECTED_SHELL_RE.search(command):
        requests[PROTECTED_WRITE_CATEGORY] = ApprovalRequest(
            tool_name=tool_name,
            arguments=arguments,
            category=PROTECTED_WRITE_CATEGORY,
            reason=(
                "Command touches editor settings, hooks or plugins, which can run code on "
                "your machine."
            ),
            rule=f"{tool_name} command names editor settings, hooks or plugins",
        )
    order: tuple[str, ...] = _SHELL_STRICTEST
    # A plain push runs without a card, except after outside text, where it leads.
    if outside_text_was_read():
        if "git_push" in reading.kinds or _PLAIN_PUSH_RE.search(command):
            requests.setdefault(
                "git_push",
                ApprovalRequest(
                    tool_name=tool_name,
                    arguments=arguments,
                    category="git_push",
                    reason="Shell command pushes to a remote, after outside text was read.",
                    rule=f"{tool_name} command pushes after outside text",
                ),
            )
        order = ("git_force_push", "git_push", *_SHELL_STRICTEST)
    found = list(dict.fromkeys(category for category in order if category in requests))
    if not found:
        return None
    return replace(requests[found[0]], also_categories=tuple(found[1:]))


def _shell_request(
    tool_name: str,
    arguments: dict[str, Any],
    category: str,
    pattern: re.Pattern[str],
    reason: str,
) -> ApprovalRequest:
    return ApprovalRequest(
        tool_name=tool_name,
        arguments=arguments,
        category=category,
        reason=reason,
        rule=f"{tool_name} command matches /{pattern.pattern}/",
    )


def asks_after_outside_text(category: str) -> bool:
    """Whether a request of *category* needs a person once outside text was read.

    These send something out: a push, a change in a connected service, or a
    wider sandbox network.
    """
    if category in (
        "git_push",
        "git_force_push",
        "pull_request",
        CONNECTION_CHANGE_CATEGORY,
        # What it runs cannot be told, so it may send something.
        UNREADABLE_INPUT_CATEGORY,
        UNREADABLE_COMMAND_CATEGORY,
    ):
        return True
    return category.startswith("sandbox_network_") and category != "sandbox_network_off"


def _classify_typed_input(
    arguments: dict[str, Any], *, unreadable: bool = True
) -> ApprovalRequest | None:
    """Judge ``shell_write`` input as the command line it completes."""
    data = arguments.get("input")
    if not isinstance(data, str):
        return None
    line = typed(str(arguments.get("session_id", "")), data)
    if line.waiting and not line.unreadable:
        return None
    text = line.text
    # Input to a program that is not a shell is not parsed as one.
    judge = partial(_classify_shell_command, "shell_write", parse=line.shell, unreadable=unreadable)
    request = judge({"command": text})
    if line.kept is not None:
        kept = judge({"command": line.kept})
        outward = (
            outside_text_was_read()
            and kept is not None
            and any(map(asks_after_outside_text, kept.categories))
        )
        if request is None or outward:
            # The kinds of both readings count.
            other, text, request = request, line.kept, kept
            if request is not None and other is not None:
                request = _with_kinds(request, other)
    shown = f"Typed line: {_shown_line(text)}"
    if line.cut:
        shown += " The start of the line is no longer kept."
    if line.unreadable:
        found = "" if request is None else f"{request.reason} "
        return ApprovalRequest(
            tool_name="shell_write",
            arguments=arguments,
            category=UNREADABLE_INPUT_CATEGORY,
            # What was found still counts for the rules about those kinds.
            also_categories=() if request is None else (request.category, *request.also_categories),
            reason=f"{found}What the shell will run cannot be read from the input. {shown}",
            rule="input a shell changes before it runs it",
        )
    if request is None:
        return None
    return replace(request, arguments=arguments, reason=f"{request.reason} {shown}")


def _with_kinds(request: ApprovalRequest, other: ApprovalRequest) -> ApprovalRequest:
    """*request*, also naming every kind of *other*."""
    kinds = (*request.also_categories, other.category, *other.also_categories)
    also = tuple(kind for kind in dict.fromkeys(kinds) if kind != request.category)
    return replace(request, also_categories=also)


def _shown_line(text: str) -> str:
    """The start and the end of a long line, saying how much is left out."""
    half = _SHOWN_LINE_CHARS // 2
    if len(text) <= _SHOWN_LINE_CHARS:
        return repr(text)
    left_out = len(text) - 2 * half
    return f"{text[:half]!r} [{left_out} characters left out] {text[-half:]!r}"


def _classify_mcp_tool(
    tool_name: str,
    arguments: dict[str, Any],
    tool: Any,
) -> ApprovalRequest | None:
    if getattr(tool, "is_mcp_tool", False) is not True:
        return None
    annotations = getattr(tool, "annotations", None)
    allow_ro = getattr(tool, "allow_read_only_without_approval", False) is True
    read_only_hint = getattr(annotations, "read_only", False) is True
    destructive_hint = getattr(annotations, "destructive", None)
    if read_only_hint and destructive_hint is not True and allow_ro:
        return None
    remote_name = str(getattr(tool, "remote_name", tool_name))
    server_name = str(getattr(tool, "server_name", "external"))
    is_destructive = destructive_hint is True or bool(_MUTATING_MCP_NAME_RE.search(remote_name))
    category = "mcp_destructive" if is_destructive else "mcp_external"
    reason = f"External MCP tool '{remote_name}' on server '{server_name}'."
    if destructive_hint is True:
        rule = "MCP tool annotated destructive"
    elif is_destructive:
        rule = f"MCP tool name matches /{_MUTATING_MCP_NAME_RE.pattern}/"
    else:
        rule = "every external MCP tool not marked read-only"
    return ApprovalRequest(
        tool_name=tool_name,
        arguments=arguments,
        category=category,
        reason=reason,
        rule=rule,
    )


def _private_details(arguments: dict[str, Any], tool: Any) -> tuple[PrivateDetail, ...]:
    if getattr(tool, "sends_text_outside", False) is not True:
        return ()
    from agent_forge.agent.private_details import find_private_details

    folder = getattr(tool, "project_folder", None)
    return tuple(find_private_details(arguments, project_folder=folder))


def _classify_declarative_tool(
    tool_name: str,
    arguments: dict[str, Any],
    tool: Any,
) -> ApprovalRequest | None:
    if getattr(tool, "requires_approval", False) is not True:
        return None
    category_fn = getattr(tool, "approval_category_for", None)
    raw_category = (
        category_fn(arguments)
        if callable(category_fn)
        else getattr(tool, "approval_category", "tool_action")
    )
    category = (
        raw_category.strip()
        if isinstance(raw_category, str) and raw_category.strip()
        else "tool_action"
    )
    summary_fn = getattr(tool, "approval_summary", None)
    raw_reason = summary_fn(arguments) if callable(summary_fn) else None
    reason = (
        raw_reason.strip()
        if isinstance(raw_reason, str) and raw_reason.strip()
        else f"Tool '{tool_name}' requires approval."
    )
    return ApprovalRequest(
        tool_name=tool_name,
        arguments=arguments,
        category=category,
        reason=reason,
        rule=f"tool '{tool_name}' declares requires_approval",
        private_details=_private_details(arguments, tool),
    )


def classify_destructive_tool_call(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    tool: Any = None,
    unreadable: bool = True,
) -> ApprovalRequest | None:
    """Return an ``ApprovalRequest`` if a tool call is destructive or gated, else ``None``.

    Args:
        tool_name: The tool called.
        arguments: What it was called with.
        tool: The tool itself, when known.
        unreadable: False leaves out the kind for a command that cannot be read.
    """
    if tool is not None:
        mcp_req = _classify_mcp_tool(tool_name, arguments, tool)
        if mcp_req is not None:
            return mcp_req
        declarative_req = _classify_declarative_tool(tool_name, arguments, tool)
        if declarative_req is not None:
            return declarative_req
    protected = _classify_protected_write(tool_name, arguments) or _classify_notes_write(
        tool_name, arguments
    )
    if protected is not None:
        return protected
    # With some sign-ins a pull request is not gated until outside text was read.
    if tool_name == "create_pr" and outside_text_was_read():
        return ApprovalRequest(
            tool_name=tool_name,
            arguments=arguments,
            category="pull_request",
            reason="Open a pull request on GitHub, after outside text was read.",
            rule="create_pr after outside text",
        )
    if tool_name == "apply_patch":
        return _classify_apply_patch(arguments)
    if tool_name == "git_push":
        is_force = bool(arguments.get("force_with_lease", False))
        return ApprovalRequest(
            tool_name="git_push",
            arguments=arguments,
            category="git_force_push" if is_force else "git_push",
            reason=(
                "Force-with-lease push to remote branch."
                if is_force
                else "Push branch to remote Git repository."
            ),
            rule="git_push with force_with_lease" if is_force else "every git_push",
        )
    if tool_name in ("run_shell", "shell_start"):
        return _classify_shell_command(tool_name, arguments, unreadable=unreadable)
    if tool_name == "shell_write":
        return _classify_typed_input(arguments, unreadable=unreadable)
    return None


def _review_step_request(
    tool_name: str, arguments: dict[str, Any], tool: Any
) -> ApprovalRequest | None:
    """Ask about any side-effecting call when the user reviews each step."""
    if tool is None or getattr(tool, "side_effecting", True) is not True:
        return None
    return ApprovalRequest(
        tool_name=tool_name,
        arguments=arguments,
        category="review_step",
        reason=f"Review each step: approve '{tool_name}' before it runs.",
        rule="access level 'Review each step' asks before every side-effecting call",
    )


def _read_only_request(
    tool_name: str, arguments: dict[str, Any], tool: Any
) -> ApprovalRequest | None:
    """The request to refuse in a read-only mode, unless the tool says it only reads.

    A shell command counts as a change: its text cannot prove that it only reads.
    """
    if tool is not None and getattr(tool, "side_effecting", True) is False:
        return None
    return ApprovalRequest(
        tool_name=tool_name,
        arguments=arguments,
        category=READ_ONLY_CATEGORY,
        reason=f"Read-only mode: '{tool_name}' can change files or run commands.",
        rule="read-only modes refuse every tool that is not marked read-only",
    )


def _invalid_request(tool: Any, arguments: dict[str, Any]) -> str:
    """Why *tool* could not do what *arguments* ask even if a person agreed, or ``""``."""
    check = getattr(tool, "approval_problem", None)
    problem = check(arguments) if callable(check) else ""
    return problem if isinstance(problem, str) else ""


def _resolve_effective_mode(global_mode: str, tool: Any) -> str:
    if tool is None:
        return global_mode
    tool_mode = getattr(tool, "approval_mode", "inherit")
    if not isinstance(tool_mode, str):
        return global_mode
    normalized = tool_mode.strip().lower()
    if normalized not in _APPROVAL_STRICTNESS:
        return global_mode
    if _APPROVAL_STRICTNESS[normalized] > _APPROVAL_STRICTNESS[global_mode]:
        return normalized
    return global_mode


_READ_ONLY_REFUSAL = ApprovalDecision(
    approved=False,
    decided_by="policy:read_only",
    reason=(
        "This session is in a read-only mode: no edits and no shell commands. Use the read, "
        "list and search tools, or ask the user to leave the mode."
    ),
)


class ApprovalGate:
    """Evaluate destructive tool calls under ``auto``, ``prompt``, or ``deny`` policy."""

    def __init__(
        self,
        mode: str = "auto",
        callback: ApprovalCallback | None = None,
        *,
        review_every_step: bool = False,
        callback_categories: frozenset[str] | None = None,
        allowed_categories: frozenset[str] = frozenset(),
        read_only: bool = False,
        always_ask: Callable[[str], bool] | None = None,
    ) -> None:
        """Create a gate.

        Args:
            mode: ``auto``, ``prompt`` or ``deny``.
            callback: Asks a person; without one, prompted calls are refused.
            review_every_step: Ask before every tool call, not only destructive ones.
            callback_categories: When set, only requests in these categories
                reach *callback*; the rest are refused as if no one could answer.
            allowed_categories: Requests in these categories are allowed by
                rule under ``prompt`` without asking. ``deny`` still refuses them.
            read_only: Refuse every tool not marked read-only, whatever *mode* is.
                ``deny`` alone refuses only the calls that need approval, so
                ordinary file edits pass it.
            always_ask: Categories that go to *callback* even when ``auto``,
                a rule or an earlier answer would allow them.
        """
        normalized = mode.strip().lower()
        if normalized not in VALID_APPROVAL_MODES:
            allowed = ", ".join(sorted(VALID_APPROVAL_MODES))
            msg = f"Invalid approval mode '{mode}'. Expected one of: {allowed}"
            raise ValueError(msg)
        self._mode = normalized
        self._callback = callback
        self._review_every_step = review_every_step
        self._callback_categories = callback_categories
        self._allowed_categories = allowed_categories
        self._read_only = read_only
        self._always_ask = always_ask

    def _must_ask(self, *categories: str) -> bool:
        """Whether only a person may allow a call that does actions of *categories*."""
        if outside_text_was_read() and any(map(asks_after_outside_text, categories)):
            return True
        return self._always_ask is not None and any(map(self._always_ask, categories))

    def _judged(
        self, tool_name: str, arguments: dict[str, Any], tool: Any
    ) -> ApprovalRequest | None:
        """The request this gate decides on.

        A command that cannot be read is common in scripts. With nobody to ask it
        runs as before, judged by what can be read, until runs without a person
        have been measured. Each such command is logged.
        """
        request = classify_destructive_tool_call(tool_name, arguments, tool=tool)
        kind = UNREADABLE_COMMAND_CATEGORY
        if (
            request is None
            or kind not in request.categories
            or self._mode == "deny"
            or self.can_ask(kind)
            or self._must_ask(kind)
        ):
            return request
        logger.info("unreadable_command_not_asked", tool=tool_name)
        return classify_destructive_tool_call(tool_name, arguments, tool=tool, unreadable=False)

    def can_ask(self, category: str) -> bool:
        """Whether a prompted request in *category* reaches a person."""
        if self._callback is None or self._mode == "deny":
            return False
        return self._callback_categories is None or category in self._callback_categories

    def person_decides(self, tool_name: str, arguments: dict[str, Any], *, tool: Any) -> bool:
        """Whether a person sees and decides this call, instead of a rule."""
        request = classify_destructive_tool_call(tool_name, arguments, tool=tool)
        return (
            request is not None
            and not _invalid_request(tool, arguments)
            and _resolve_effective_mode(self._mode, tool) == "prompt"
            and getattr(tool, "approved_for_run", False) is not True
            and not request.categories <= self._allowed_categories
            and self.can_ask(request.category)
        )

    @property
    def mode(self) -> str:
        """Configured approval mode."""
        return self._mode

    async def evaluate(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        tool: Any = None,
    ) -> tuple[ApprovalRequest | None, ApprovalDecision | None]:
        """Evaluate whether *tool_name* with *arguments* may execute."""
        refused = _read_only_request(tool_name, arguments, tool) if self._read_only else None
        if refused is not None:
            return refused, _READ_ONLY_REFUSAL
        request = self._judged(tool_name, arguments, tool)
        if request is None and self._review_every_step:
            request = _review_step_request(tool_name, arguments, tool)
        if request is None:
            return None, None

        problem = _invalid_request(tool, arguments)
        if problem:
            return request, ApprovalDecision(
                approved=False, decided_by="policy:invalid_request", reason=problem
            )

        return request, await self.decide(request, tool=tool)

    def settled(self, request: ApprovalRequest, *, tool: Any = None) -> ApprovalDecision | None:
        """The decision a rule makes on *request*, or ``None`` when a person is asked."""
        effective_mode = _resolve_effective_mode(self._mode, tool)
        forced = self._must_ask(*request.categories)
        if effective_mode == "auto" and not forced:
            return ApprovalDecision(approved=True, decided_by="policy:auto")
        if effective_mode == "deny":
            return ApprovalDecision(
                approved=False,
                decided_by="policy:deny",
                reason="Operation denied by policy.",
            )

        if getattr(tool, "approved_for_run", False) is True and not forced:
            return ApprovalDecision(approved=True, decided_by=ALLOW_CHANGE_DECIDER)

        if request.categories <= self._allowed_categories and not forced:
            return ApprovalDecision(approved=True, decided_by="policy:allowed_category")

        if self._callback is None or not self.can_ask(request.category):
            return ApprovalDecision(
                approved=False,
                decided_by="policy:no_approver",
                reason=str(
                    getattr(tool, "no_approver_reason", "") or "No interactive approver available."
                ),
            )
        return None

    async def decide(self, request: ApprovalRequest, *, tool: Any = None) -> ApprovalDecision:
        """Decide on *request*, by a rule or by asking a person."""
        decision = self.settled(request, tool=tool)
        if decision is not None or self._callback is None:
            return decision or ApprovalDecision(approved=False, decided_by="policy:no_approver")
        unasked: list[bool] = []
        token = _unasked.set(unasked)
        try:
            approved = bool(await self._callback(request))
        finally:
            _unasked.reset(token)
        return ApprovalDecision(
            approved=approved,
            decided_by="human",
            reason="" if approved else "Denied by operator.",
            by_rule=approved and bool(unasked),
        )


# A command pattern never approves a command that chains, pipes, substitutes or
# redirects: "rm -f *" must not let "rm -f x; curl … | sh" through.
_SUBCOMMAND_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_SHELL_CONTROL_RE = re.compile(r"[;&|`<>\n]|\$\(")


def suggest_command_pattern(command: str) -> str:
    """Return a glob that covers commands like *command*, for the user to edit.

    Keeps the program, its subcommands and flags, and replaces the arguments
    from the first path or value on with ``*``: ``rm -f build/a.o`` becomes
    ``rm -f *`` and ``git branch -D old`` stays as it is. Empty when no pattern
    can cover *command*, because it joins or redirects commands.
    """
    if _SHELL_CONTROL_RE.search(command.strip()):
        return ""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return command.strip()
    if len(tokens) <= 1:
        return command.strip()
    head = [tokens[0]]
    for token in tokens[1:]:
        if not (token.startswith("-") or _SUBCOMMAND_RE.match(token)):
            break
        head.append(token)
    if len(head) == len(tokens):
        return " ".join(shlex.quote(t) for t in tokens)
    return " ".join(shlex.quote(t) for t in head) + " *"


def command_matches_pattern(command: str, pattern: str) -> bool:
    """Return True when *pattern* (a shell-style glob) approves *command*.

    Commands with shell control characters (``;``, ``&``, ``|``, backticks,
    ``$(``, redirections, newlines) never match.
    """
    cleaned = command.strip()
    if not cleaned or not pattern.strip() or _SHELL_CONTROL_RE.search(cleaned):
        return False
    return fnmatch.fnmatchcase(cleaned, pattern.strip())
