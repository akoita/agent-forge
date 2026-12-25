"""Super-Agent supervisor: a chat session whose tools start and manage threads.

The supervisor is an ordinary ACP session with the ``supervisor`` role. It
uses the session's model and the normal agent loop, but its only tools act on
:class:`~agent_forge.super_agent.super_threads.ThreadService`. It has no sandbox, never
edits files, and never answers another thread's approval (RFC-006).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.approvals import LANDING_CATEGORY
from agent_forge.agent.frozen_spec import SpecError
from agent_forge.agent.session import SessionStore
from agent_forge.orchestration.super_agent_work import CHECK_COMMAND_KEY
from agent_forge.orchestration.super_spec import read_thread_spec, spec_line
from agent_forge.orchestration.thread_outside_text import report_read_outside
from agent_forge.outside_text import METADATA_KEY
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig
from agent_forge.super_agent.checkout_git import (
    CheckoutGitError,
    checkout_status,
    commit_checkout,
    unstage_checkout,
)
from agent_forge.super_agent.super_thread_state import CHAT_ID_KEY, _host_run_text
from agent_forge.super_agent.super_threads import ThreadError, ThreadService
from agent_forge.super_agent.supervisor_files import workspace_read_tools
from agent_forge.super_agent.supervisor_prompt import build_supervisor_prompt
from agent_forge.super_agent.swarm_plans import (
    PLAN_DIR,
    SwarmPlanError,
    list_plans,
    load_plan,
    merge_plan,
)
from agent_forge.super_agent.turn_roles import AGENT_ROLE, SUPERVISOR_ROLE
from agent_forge.tools.base import Tool, ToolRegistry, ToolResult

if TYPE_CHECKING:
    from agent_forge.super_agent.super_swarms import SwarmService

_MAX_WAIT_SECONDS = 900.0
_DEFAULT_WAIT_SECONDS = 300.0

WebAccessLevel = Literal["", "fetch", "search"]
"""What web access the Super-Agent has: none, fetch only, or fetch and search."""


def supervisor_web_access(cfg: Any, *, full_access: bool) -> WebAccessLevel:
    """The web access a Super-Agent turn gets: only at the Full access level (#635)."""
    if not full_access:
        return ""
    settings = getattr(cfg, "web", None)
    # An empty provider means the keyless default at this level (#664).
    return "fetch" if getattr(settings, "search_provider", "") == "none" else "search"


def with_supervisor_web_tools(registry: ToolRegistry, cfg: Any, web: str) -> ToolRegistry:
    """Add ``web_fetch``, and ``web_search`` unless it is turned off, for *web* access.

    Fetches go through a short-lived egress proxy that allows any public host
    and still refuses private, loopback, link-local and metadata addresses.
    """
    if web:
        from agent_forge.tools.web import attach_web_tools

        attach_web_tools(cfg, registry, enabled=True, allow_any_public=True)
    return registry


class NullSandbox(Sandbox):
    """Sandbox for a session that runs no commands: every call is refused."""

    ends_commands = True
    read_only_paths = None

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
        why = "check did not finish in time" if item.get("check_timed_out") else "no check command"
        parts.append(f"unchecked ({why})")
    for problem in item.get("problems") or []:
        parts.append(f"worker reported a problem: {problem['detail']}")
    if item.get("spec"):
        parts.append(spec_line(item["spec"]))
    if item.get("current_step"):
        parts.append(f"now: {item['current_step']}")
    if item.get("can_recheck"):
        parts.append("its change is kept; rerun_check checks it again")
    if item.get("step_progress"):
        parts.append(item["step_progress"])
    if item.get("host_request"):
        hosts = ", ".join(item["host_request"]["hosts"])
        parts.append(f"waits for the user to allow or decline {hosts} on the thread")
    if item.get("detail") and item["status"] not in ("running", "queued"):
        parts.append(item["detail"])
    return " | ".join(parts)


_BEHIND_ADVICE = (
    "The user's branch is behind its remote, so the thread waits for their answer. Say so in "
    "one sentence. They can press Update and start, or Start anyway, on the thread. If they "
    "ask you to update, call pull_branch: the thread then starts by itself."
)

Action = Callable[[dict[str, Any]], Awaitable[str]]

#: Thread kinds whose kept changes a check command can check.
_CHECKED_KINDS = frozenset({"implement", "fix", "test"})

_WHEN_DONE_TEXT = {
    "ask": "wait for the user to choose Merge or Open PR",
    "apply": "apply to the user's files when their check passed",
    "merge": "merge into the current branch",
    "pull_request": "open a pull request",
}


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
        category: str = "thread_integration",
        always_ask: bool = False,
        confirm_landing: Callable[[], bool] | None = None,
    ) -> None:
        self._name = name
        self._description = description
        self._parameters = parameters
        self._action = action
        self._side_effecting = side_effecting
        # A merge or an apply that has begun should end; waiting on threads need not.
        self.stop_grace_seconds = 60.0 if side_effecting else 0.0
        self._requires_approval = requires_approval
        self._summary = summary
        self._category = category
        self._always_ask = always_ask
        # Asked on every call: the answer changes when a turn reads outside text.
        self._confirm_landing = confirm_landing or (lambda: False)
        #: Whether a thread stopped for refusals since the user's message, so this call waits.
        self.stopped_since_asked: Callable[[], bool] = lambda: False
        #: Whether a call's text holds the words of a thread that read outside text.
        self.holds_outside_text: Callable[[str], bool] = lambda _output: False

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
        return self._requires_approval or self._asks_each_time()

    @property
    def approval_mode(self) -> str:
        """``prompt`` for tools the user must approve even when approvals are automatic."""
        return "prompt" if self._always_ask or self._asks_each_time() else "inherit"

    @property
    def approval_category(self) -> str:
        """Approval category shown to the user."""
        return LANDING_CATEGORY if self._asks_each_time() else self._category

    def _asks_each_time(self) -> bool:
        return self._confirm_landing() or self.stopped_since_asked()

    def approval_summary(self, arguments: dict[str, Any]) -> str:
        """Readable approval prompt."""
        summary = (
            self._summary(arguments)
            if self._summary is not None
            else super().approval_summary(arguments)
        )
        if self.stopped_since_asked():
            return f"A thread stopped after refused actions. {summary}"
        return summary

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:  # noqa: ARG002
        """Run the action and turn thread errors into tool errors."""
        output, error = "", None
        try:
            output = await self._action(arguments)
        except (ThreadError, CheckoutGitError) as exc:
            error = str(exc)
        # A result or error need not name its thread, so the arguments are read too.
        report = "\n".join([output, error or "", json.dumps(arguments, default=str)])
        marked = await asyncio.to_thread(self.holds_outside_text, report)
        return ToolResult(
            output=output,
            error=error,
            exit_code=0 if error is None else 1,
            metadata={METADATA_KEY: True} if marked else {},
        )


def _str_arg(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    return value.strip() if isinstance(value, str) else ""


_ID_PARAM = {"type": "string", "description": "Thread id, for example tkt-1a2b3c4d5e."}


def _refuse_held(held: list[str]) -> None:
    """Refuse to land work that waits for a person to look at what it adds."""
    if held:
        raise ThreadError(
            "You cannot land this, it waits for the user to look first. "
            + " ".join(f"{line}." for line in held)
            + " Tell the user which files these are and to land the work themselves, from "
            "its card or with /threads. You may open a pull request for it."
        )


def _refuse_host_run_files(files: list[str]) -> None:
    """Refuse to land files that run on the user's computer: only the user decides that."""
    if files:
        raise ThreadError(
            f"You cannot land this: {_host_run_text(files)}. Tell the user which files "
            "these are and to land the work themselves, from its card or with /threads."
        )


@dataclass
class _Actions:
    """The supervisor tools' actions over one workspace."""

    service: ThreadService
    workspace: Path
    provider: str | None
    model: str | None
    #: The Super-Agent chat whose tools these are; its new threads carry it (#741).
    chat_id: str = ""

    async def start(self, args: dict[str, Any]) -> str:
        scope = args.get("scope")
        kind = _str_arg(args, "kind") or "implement"
        instructions = _str_arg(args, "instructions")
        metadata: dict[str, Any] | None = None
        note = ""
        try:
            spec = read_thread_spec(
                self.workspace, _str_arg(args, "spec_file"), _str_arg(args, "spec_digest"), kind
            )
        except SpecError as exc:
            return f"NOT started: {exc}\nTell the user this in plain words. Do not edit the spec."
        if spec is not None:
            note = (
                f"\nHeld to the approved spec {spec.title} ({spec.digest[:12]}): its checks "
                "decide the work, and the card shows them. Tell the user the digest."
            )
        # A spec's own checks judge the thread, so the model picks no other check.
        check = "" if spec is not None else _str_arg(args, "check_command").strip()
        # The folder's check command, which the user set, wins over the one the
        # model picked (petstore run 2: "mvn -B test" replaced "mvn -q test").
        folder_check = str(self.service.settings(self.workspace)["effective_verify_command"] or "")
        if check and kind in _CHECKED_KINDS and folder_check.strip():
            note = (
                f"\nThe folder's check command `{folder_check.strip()}` checks this thread, "
                f"not `{check}`: the folder setting wins. Tell the user if that matters."
            )
            check = folder_check.strip()
        elif check and kind in _CHECKED_KINDS:
            # The thread's own check: it passes or fails on the card (#733).
            metadata = {CHECK_COMMAND_KEY: check}
        if check and kind in _CHECKED_KINDS:
            instructions += (
                f"\n\nYour work is checked with `{check}` when you finish. Run it "
                "yourself first and fix what fails."
            )
        if self.chat_id:
            metadata = {**(metadata or {}), CHAT_ID_KEY: self.chat_id}
        item = await self.service.start_thread(
            self.workspace,
            title=_str_arg(args, "title"),
            instructions=instructions,
            kind=kind,
            scope=scope if isinstance(scope, list) else None,
            provider=self.provider,
            model=self.model,
            metadata=metadata,
            spec=spec,
        )
        if item.get("behind"):
            return f"NOT started: {_thread_line(item)}{note}\n{_BEHIND_ADVICE}"
        if item.get("start_note"):
            note += f"\nTell the user: {item['start_note']}"
        return f"Started thread: {_thread_line(item)}{note}"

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
        if item.get("problems"):
            lines += ["", "Problems the worker reported:"]
            lines += [f"- {p['kind']}: {p['detail']}" for p in item["problems"]]
        if item.get("allowed_hosts"):
            lines += ["", f"The user allowed for this run: {', '.join(item['allowed_hosts'])}"]
        if item.get("declined_hosts"):
            lines += ["", f"The user declined: {', '.join(item['declined_hosts'])}"]
        if item.get("step_output"):
            lines += ["", "The running command's last output:", item["step_output"]]
        # State notes too: they hold the user's answers, such as "You allowed ...".
        steps = [a["text"] for a in item["activity"]][-15:]
        if steps:
            lines += ["", 'Recent steps ("you" is the user):', *[f"- {s}" for s in steps]]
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
            "repeat": "Not sent again: the current attempt already has this instruction.",
            "rerun": "The thread runs again with this instruction.",
            "waiting": "Saved. The thread is queued, and gets it when it starts.",
            "new_thread": "That thread had ended, so a follow-up thread started.",
            "held": (
                "Saved, but the thread did NOT start: it waits for the user's approval. Tell "
                "the user to open it and press Let it run."
            ),
        }.get(item.get("outcome", ""), "Sent.")
        if item.get("behind"):
            outcome = f"Saved, but the thread did NOT start. {_BEHIND_ADVICE}"
        return f"{outcome}\n{_thread_line(item)}"

    async def rerun_check(self, args: dict[str, Any]) -> str:
        item = await self.service.recheck_thread(self.workspace, _str_arg(args, "thread_id"))
        return f"The check runs again on the same change.\n{_thread_line(item)}"

    async def start_queued(self, args: dict[str, Any]) -> str:
        item = await self.service.start_queued_thread(self.workspace, _str_arg(args, "thread_id"))
        return f"Started, above the folder's token budget.\n{_thread_line(item)}"

    async def cancel(self, args: dict[str, Any]) -> str:
        item = await self.service.cancel_thread(self.workspace, _str_arg(args, "thread_id"))
        if item["status"] == "ready":
            return f"Stopped. Its earlier finished work can land again: {_thread_line(item)}"
        return f"Cancelled: {_thread_line(item)}"

    async def integrate(self, args: dict[str, Any]) -> str:
        thread_id = _str_arg(args, "thread_id")
        _refuse_host_run_files(await self.service.host_run_files(self.workspace, [thread_id]))
        _refuse_held(await self.service.held_for_person(self.workspace, [thread_id]))
        item = await self.service.integrate_thread(self.workspace, thread_id)
        blocked = item.get("integration")
        if blocked:
            return (
                f"Not merged: {blocked.get('detail', '')}\n"
                "The work stays committed on the thread's branch. Tell the user what blocks "
                "the merge.\n"
                f"{_thread_line(item)}"
            )
        return f"Integration result: {_thread_line(item)}"

    async def open_pr(self, args: dict[str, Any]) -> str:
        item = await self.service.open_thread_pr(self.workspace, _str_arg(args, "thread_id"))
        return f"Pull request: {item.get('pr_url', '')}\n{_thread_line(item)}"

    async def apply(self, args: dict[str, Any]) -> str:
        thread_id = _str_arg(args, "thread_id")
        _refuse_host_run_files(await self.service.host_run_files(self.workspace, [thread_id]))
        _refuse_held(await self.service.held_for_person(self.workspace, [thread_id]))
        item = await self.service.apply_thread(
            self.workspace, thread_id, markers=bool(args.get("markers"))
        )
        blocked = item.get("integration")
        if blocked:
            return f"{blocked.get('detail', '')}\n{_thread_line(item)}"
        return f"{item.get('detail') or 'Applied to the user files.'}\n{_thread_line(item)}"

    async def apply_many(self, args: dict[str, Any]) -> str:
        ids = args.get("thread_ids")
        if not isinstance(ids, list) or not ids:
            raise ThreadError("Name the threads to apply in thread_ids.")
        thread_ids = [str(i) for i in ids]
        _refuse_host_run_files(await self.service.host_run_files(self.workspace, thread_ids))
        _refuse_held(await self.service.held_for_person(self.workspace, thread_ids))
        batch = await self.service.apply_threads(self.workspace, thread_ids)
        output = str(batch.get("output") or "")
        return str(batch["detail"]) + (f"\nEnd of the check output:\n{output}" if output else "")

    async def resolve(self, args: dict[str, Any]) -> str:
        item = await self.service.resolve_thread(self.workspace, _str_arg(args, "thread_id"))
        return (
            "The thread is resolving the clash with the user's files; apply it when it is "
            f"ready again.\n{_thread_line(item)}"
        )

    async def pull(self, _args: dict[str, Any]) -> str:
        return await self.service.pull(self.workspace)

    async def git_status(self, _args: dict[str, Any]) -> str:
        return (await checkout_status(self.workspace)).text()

    async def git_commit(self, args: dict[str, Any]) -> str:
        paths = args.get("paths")
        return await commit_checkout(
            self.workspace,
            _str_arg(args, "message"),
            paths=[str(p) for p in paths] if isinstance(paths, list) else None,
            include_all=args.get("all") is True,
        )

    async def git_unstage(self, args: dict[str, Any]) -> str:
        paths = args.get("paths")
        return await unstage_checkout(
            self.workspace, [str(p) for p in paths] if isinstance(paths, list) else None
        )

    async def set_when_done(self, args: dict[str, Any]) -> str:
        choice = _str_arg(args, "when_done")
        if choice == "apply":
            # Changing files without asking is the user's own switch, never the model's.
            raise ThreadError(
                "Only the user can turn on Apply as they finish, in Threads > Thread settings."
            )
        self.service.set_on_ready(self.workspace, choice)
        return f"Saved: finished threads now {_WHEN_DONE_TEXT.get(choice, choice)}."


def _swarm_line(item: dict[str, Any]) -> str:
    usage = item["usage"]
    parts = [
        f"`{item['id']}`",
        item["state"],
        item["pattern"],
        item["title"],
        f"${usage['cost_usd']:.3f} of ${item['caps']['max_cost_usd']:.2f}",
    ]
    counts = ", ".join(f"{n} {status}" for status, n in sorted(item["counts"].items()))
    if counts:
        parts.append(counts)
    if item.get("detail"):
        parts.append(item["detail"].splitlines()[0])
    return " | ".join(parts)


def _member_lines(item: dict[str, Any]) -> list[str]:
    rows = []
    for member in item["members"]:
        model = f" ({member['model']})" if member["model"] else ""
        line = f"- `{member['thread_id'] or '-'}` {member['status']} {member['title']}{model}"
        if member.get("depends_on"):
            line += f", after {', '.join(member['depends_on'])}"
        if member.get("merged"):
            line += ", merged onto the swarm branch"
        if member["detail"] and member["status"] != "running":
            line += f": {member['detail']}"
        rows.append(line)
    return rows


def _candidate_line(c: dict[str, Any]) -> str:
    diff = c["diff"]
    size = (
        f"{diff['files']} files, +{diff['insertions']} -{diff['deletions']}"
        if diff
        else "size unknown"
    )
    check = "check passed" if c["checked"] else "not checked"
    model = f" ({c['model']})" if c["model"] else ""
    line = f"- `{c['thread_id']}` {c['title']}{model}: {check}, {size}"
    if c.get("recommended"):
        line += ", judge's pick"
    if c["chosen"]:
        line += ", chosen"
    if c["note"]:
        line += f"\n  Worker's note: {c['note']}"
    return line


def _report_lines(report: dict[str, Any]) -> list[str]:
    """A review swarm's claims, kept ones first, with each checker's verdict."""
    claims = report.get("claims") or []
    if not claims:
        return ["The reviewers reported no claims."]
    kept = [c for c in claims if c.get("verdict") != "refuted"]
    out = [f"Claims that hold or were not checked ({len(kept)}):"]
    for c in kept:
        where = (
            f" ({c['file']}{':' + str(c['line']) if c.get('line') else ''})"
            if c.get("file")
            else ""
        )
        out.append(f"- [{c.get('verdict')}] {c['title']}{where}: {c.get('detail', '')}")
    refuted = [c for c in claims if c.get("verdict") == "refuted"]
    if refuted:
        out.append(f"Refuted and dropped ({len(refuted)}):")
        out += [f"- {c['title']}: {c.get('reason', '')}" for c in refuted]
    return out


def _hypothesis_lines(report: dict[str, Any]) -> list[str]:
    """A hypothesis swarm's verdicts, supported ones first, with their evidence."""
    rows = sorted(report.get("hypotheses") or [], key=lambda r: r.get("verdict") != "supported")
    out = ["Hypotheses:"]
    for r in rows:
        out.append(f"- [{r.get('verdict')}] {r.get('hypothesis') or r.get('title')}")
        if r.get("evidence"):
            out.append(f"  Evidence: {r['evidence']}")
        if r.get("verdict") == "supported" and r.get("fix"):
            out.append(f"  Suggested fix: {r['fix']}")
    return out


def _judgment_lines(item: dict[str, Any], found: list[dict[str, Any]]) -> list[str]:
    """The judge's recommendation, or why there is none yet."""
    if item.get("judging"):
        return ["", "The judge is still comparing the candidates."]
    record = item.get("judgment") or {}
    if not record:
        return []
    titles = {c["thread_id"]: c["title"] for c in found}
    winner = str(record.get("recommended") or "")
    if not winner:
        return ["", f"No judge's pick: {record.get('error') or record.get('reason') or 'none'}"]
    line = (
        f"Judge's pick: {titles.get(winner, record.get('title', winner))}, "
        f"{float(record.get('confidence') or 0):.0%} confident"
    )
    used = record.get("policies") or []
    if used:
        line += f" ({', '.join(used)})"
    out = ["", line + "."]
    if record.get("reason"):
        out.append(f"Judge's reason: {record['reason']}")
    return out


def _plan_members(
    args: dict[str, Any], provider: str | None, model: str | None
) -> list[dict[str, Any]]:
    """Turn the tool's plan into swarm members, filling the session's model."""
    raw = args.get("members")
    members: list[dict[str, Any]] = []
    if isinstance(raw, list) and raw:
        for entry in raw:
            if isinstance(entry, dict):
                members.append(dict(entry))
    elif _str_arg(args, "pattern") == "review":
        raw_lenses = args.get("lenses")
        lenses = (
            [str(x) for x in raw_lenses if str(x).strip()] if isinstance(raw_lenses, list) else []
        )
        instructions = _str_arg(args, "instructions") or "-"
        members = [
            {
                "title": f"{lens.strip().capitalize()} review",
                "instructions": instructions,
                "lens": lens,
            }
            for lens in lenses or ["correctness"]
        ]
    elif _str_arg(args, "pattern") == "hypothesis":
        raw = args.get("hypotheses")
        ideas = [str(x).strip() for x in raw if str(x).strip()] if isinstance(raw, list) else []
        instructions = _str_arg(args, "instructions") or "-"
        members = [
            {
                "title": f"Hypothesis {i}",
                "instructions": instructions,
                "hypothesis": idea,
            }
            for i, idea in enumerate(ideas, start=1)
        ]
    else:
        count = args.get("count")
        n = int(count) if isinstance(count, int | float) and count >= 1 else 0
        instructions = _str_arg(args, "instructions")
        members = [{"title": f"Attempt {i}", "instructions": instructions} for i in range(1, n + 1)]
    for member in members:
        if not member.get("model"):
            member["provider"] = member.get("provider") or provider
            member["model"] = model
    return members


@dataclass
class _SwarmActions:
    """The supervisor's swarm tools over one workspace."""

    swarms: SwarmService
    workspace: Path
    provider: str | None
    model: str | None

    def _resolve(self, args: dict[str, Any]) -> dict[str, Any]:
        """The tool's arguments, on top of the saved plan they name, if any."""
        name = _str_arg(args, "plan")
        if not name:
            return args
        try:
            return {**merge_plan(load_plan(self.workspace, name), args), "plan": name}
        except SwarmPlanError as exc:
            raise ThreadError(str(exc)) from exc

    def summary(self, args: dict[str, Any]) -> str:
        try:
            args = self._resolve(args)
        except ThreadError as exc:
            return f"Start a swarm from a saved plan. It cannot start: {exc}"
        members = _plan_members(args, self.provider, self.model)
        defaults = self.swarms.defaults()
        raw_caps = args.get("caps")
        caps: dict[str, Any] = raw_caps if isinstance(raw_caps, dict) else {}
        cap = float(caps.get("max_cost_usd") or defaults["max_cost_usd"])
        minutes = float(caps.get("max_minutes") or defaults["max_minutes"])
        est = self.swarms.estimate(members, default_model=self.model)
        cost = f"up to ${est['cost_usd']:.2f}" if est["cost_usd"] is not None else "unknown"
        lines = [
            f"Start a {_str_arg(args, 'pattern') or '?'} swarm: {_str_arg(args, 'title')}"
            + (f" (saved plan {_str_arg(args, 'plan')})" if _str_arg(args, "plan") else ""),
            f"{len(members)} members, up to {est['per_member_tokens']:,} tokens each.",
            f"Estimated cost {cost}. Hard cap ${cap:.2f} and {minutes:g} minutes.",
        ]
        for m in members:
            line = f"- {m.get('title', '?')} ({m.get('model') or 'default model'})"
            if m.get("scope_globs"):
                line += f", changes {', '.join(map(str, m['scope_globs']))}"
            if m.get("depends_on"):
                line += f", after {', '.join(map(str, m['depends_on']))}"
            if m.get("check_command"):
                line += f", checked with `{m['check_command']}`"
            lines.append(line)
        if _str_arg(args, "select") == "auto":
            least = args.get("min_confidence") or defaults["auto_min_confidence"]
            lines.append(
                f"The judge chooses a member alone when at least {float(least):.0%} confident."
            )
        return "\n".join(lines)

    async def plans(self, _args: dict[str, Any]) -> str:
        found = list_plans(self.workspace)
        if not found:
            return f"No saved swarm plans in {PLAN_DIR}."
        lines = [f"{len(found)} saved swarm plans:"]
        for p in found:
            if p.get("error"):
                lines.append(f"- {p['name']}: broken. {p['error']}")
                continue
            line = f"- {p['name']}: {p['title']} ({p['pattern']})"
            if p.get("description"):
                line += f". {p['description']}"
            lines.append(line)
        return "\n".join(lines)

    async def start(self, args: dict[str, Any]) -> str:
        args = self._resolve(args)
        caps = args.get("caps")
        least = args.get("min_confidence")
        item = self.swarms.create(
            self.workspace,
            title=_str_arg(args, "title"),
            goal=_str_arg(args, "goal") or _str_arg(args, "instructions"),
            pattern=_str_arg(args, "pattern"),
            members=_plan_members(args, self.provider, self.model),
            caps=caps if isinstance(caps, dict) else None,
            select=_str_arg(args, "select") or "judge_then_user",
            min_confidence=float(least) if isinstance(least, int | float) else None,
            refute=args.get("refute") is not False,
        )
        item = await self.swarms.approve(self.workspace, item["id"])
        return "\n".join([f"Started swarm: {_swarm_line(item)}", *_member_lines(item)])

    async def read(self, args: dict[str, Any]) -> str:
        swarm_id = _str_arg(args, "swarm_id")
        if not swarm_id:
            items = self.swarms.list_swarms(self.workspace)
            if not items:
                return "No swarms yet."
            return "\n".join([f"{len(items)} swarms:", *map(_swarm_line, items[:20])])
        return await self._digest(self.swarms.detail(self.workspace, swarm_id))

    async def wait(self, args: dict[str, Any]) -> str:
        raw = args.get("timeout_seconds")
        timeout = float(raw) if isinstance(raw, int | float) and raw > 0 else _DEFAULT_WAIT_SECONDS
        item = await self.swarms.wait(
            self.workspace,
            _str_arg(args, "swarm_id"),
            timeout_seconds=min(timeout, _MAX_WAIT_SECONDS),
        )
        return await self._digest(item)

    async def _digest(self, item: dict[str, Any]) -> str:
        """One message for the whole swarm: state, members, and candidates to pick from."""
        lines = [_swarm_line(item)]
        if item["detail"] and "\n" in item["detail"]:
            lines += item["detail"].splitlines()[1:]
        else:
            lines += _member_lines(item)
        if item["pattern"] == "review" and item.get("report"):
            lines += ["", *_report_lines(item["report"])]
        if item["pattern"] == "hypothesis" and item.get("report"):
            lines += ["", *_hypothesis_lines(item["report"])]
        if item["pattern"] == "split" and item.get("check"):
            check = item["check"]
            lines += ["", f"Whole-goal check: {check.get('status')}. {check.get('summary', '')}"]
        if item["state"] in ("selecting", "ready") and item["pattern"] == "best_of_n":
            found = await self.swarms.candidates(self.workspace, item["id"])
            lines += ["", "Candidates the user can choose from:", *map(_candidate_line, found)]
            lines += _judgment_lines(item, found)
        elif item["state"] == "running":
            lines += ["", "Still running."]
        return "\n".join(lines)

    async def cancel(self, args: dict[str, Any]) -> str:
        item = await self.swarms.cancel(self.workspace, _str_arg(args, "swarm_id"))
        return f"Cancelled: {_swarm_line(item)}"

    async def integrate(self, args: dict[str, Any]) -> str:
        swarm_id = _str_arg(args, "swarm_id")
        thread_id = _str_arg(args, "thread_id")
        if self.swarms.detail(self.workspace, swarm_id)["pattern"] in ("review", "hypothesis"):
            item = await self.swarms.start_fix_thread(self.workspace, swarm_id)
            fix = item["selection"]
            return f"Started fix thread `{fix['thread_id']}` {fix['title']}: {_swarm_line(item)}"
        if thread_id:
            await self.swarms.select(
                self.workspace, swarm_id, thread_id, by="user", reason="approved in chat"
            )
        _refuse_host_run_files(await self.swarms.host_run_files(self.workspace, swarm_id))
        _refuse_held(await self.swarms.held_for_person(self.workspace, swarm_id))
        item = await self.swarms.integrate(self.workspace, swarm_id)
        return f"Integration result: {_swarm_line(item)}"


_SWARM_ID_PARAM = {"type": "string", "description": "Swarm id, for example swm-1a2b3c4d5e."}


def _register_swarm_tools(
    registry: ToolRegistry, acts: _SwarmActions, confirm_landing: Callable[[], bool] | None = None
) -> None:
    defaults = acts.swarms.defaults()
    registry.register(
        _ThreadTool(
            "start_swarm",
            "Start a swarm: several threads on one goal under one cost and time cap. The "
            "user approves the plan and its cost estimate first. For best_of_n, give "
            "instructions and count (or a members list to set a model per member). title, "
            "goal and pattern are required unless a saved plan gives them.",
            {
                "type": "object",
                "properties": {
                    "plan": {
                        "type": "string",
                        "description": "Name of a saved plan (list_swarm_plans). Fields you "
                        "also pass replace the plan's.",
                    },
                    "title": {"type": "string", "description": "Short title, under 60 characters."},
                    "goal": {"type": "string", "description": "What the swarm must achieve."},
                    "pattern": {
                        "type": "string",
                        "enum": ["best_of_n", "split", "review", "hypothesis"],
                    },
                    "hypotheses": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "hypothesis: one investigator per possible cause.",
                    },
                    "lenses": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "review: one reviewer per lens, default [correctness].",
                    },
                    "refute": {
                        "type": "boolean",
                        "description": "review: check each claim with a refuter (default true).",
                    },
                    "instructions": {
                        "type": "string",
                        "description": "Complete instructions every member gets.",
                    },
                    "count": {
                        "type": "integer",
                        "description": f"Number of members, default {defaults['members']}, "
                        f"at most {defaults['max_members']}.",
                    },
                    "members": {
                        "type": "array",
                        "description": "Optional: one entry per member instead of count.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "instructions": {"type": "string"},
                                "provider": {"type": "string"},
                                "model": {"type": "string"},
                                "scope_globs": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "split: the only files this part may change.",
                                },
                                "depends_on": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "split: titles of parts this one builds on.",
                                },
                                "check_command": {
                                    "type": "string",
                                    "description": "split: command that checks this part "
                                    "alone, such as its own test file. Without it the part "
                                    "is unchecked until the whole-goal check.",
                                },
                            },
                            "required": ["title", "instructions"],
                        },
                    },
                    "select": {
                        "type": "string",
                        "enum": ["judge_then_user", "user", "auto"],
                        "description": "judge_then_user (default): the judge recommends and "
                        "the user chooses. user: no judge. auto: the judge chooses alone when "
                        "confident enough; only when the user asks for it.",
                    },
                    "min_confidence": {
                        "type": "number",
                        "description": "For select auto: least judge confidence, 0.5 to 1. "
                        f"Default {defaults['auto_min_confidence']:g}.",
                    },
                    "caps": {
                        "type": "object",
                        "description": "Optional hard limits. Defaults: "
                        f"${defaults['max_cost_usd']:.2f}, {defaults['max_minutes']:g} minutes.",
                        "properties": {
                            "max_cost_usd": {"type": "number"},
                            "max_minutes": {"type": "number"},
                            "stop_after_ready": {"type": "integer"},
                        },
                    },
                },
            },
            acts.start,
            side_effecting=True,
            requires_approval=True,
            summary=acts.summary,
            category="swarm_start",
            always_ask=True,
        )
    )
    registry.register(
        _ThreadTool(
            "list_swarm_plans",
            f"List the folder's saved swarm plans ({PLAN_DIR}/<name>.yaml). Start one with "
            "start_swarm and plan.",
            {"type": "object", "properties": {}},
            acts.plans,
        )
    )
    registry.register(
        _ThreadTool(
            "read_swarm",
            "Read a swarm: state, cost so far, members, and for a finished best_of_n swarm "
            "the candidates to choose from. Without swarm_id, list the swarms.",
            {"type": "object", "properties": {"swarm_id": _SWARM_ID_PARAM}},
            acts.read,
        )
    )
    registry.register(
        _ThreadTool(
            "wait_for_swarm",
            "Wait until a swarm's members finish or a cap stops it, then return one digest "
            "of the whole swarm.",
            {
                "type": "object",
                "properties": {
                    "swarm_id": _SWARM_ID_PARAM,
                    "timeout_seconds": {
                        "type": "number",
                        "description": f"Default {_DEFAULT_WAIT_SECONDS:.0f}, at most "
                        f"{_MAX_WAIT_SECONDS:.0f}.",
                    },
                },
                "required": ["swarm_id"],
            },
            acts.wait,
        )
    )
    registry.register(
        _ThreadTool(
            "cancel_swarm",
            "Stop a swarm: cancel its members and discard their work.",
            {
                "type": "object",
                "properties": {"swarm_id": _SWARM_ID_PARAM},
                "required": ["swarm_id"],
            },
            acts.cancel,
            side_effecting=True,
        )
    )
    registry.register(
        _ThreadTool(
            "integrate_swarm",
            "Merge a finished swarm into the user's current branch. best_of_n: pass the "
            "chosen member's thread_id; the others are discarded. split: no thread_id; the "
            "swarm branch with every part is merged. review: starts one fix thread from the "
            "claims that hold. hypothesis: starts one fix thread from the supported "
            "hypotheses. The user approves each call.",
            {
                "type": "object",
                "properties": {"swarm_id": _SWARM_ID_PARAM, "thread_id": _ID_PARAM},
                "required": ["swarm_id"],
            },
            acts.integrate,
            side_effecting=True,
            requires_approval=True,
            summary=lambda args: (
                f"Merge member {args['thread_id']} of swarm {args.get('swarm_id', '?')} into "
                "your current branch, and discard the others."
                if args.get("thread_id")
                else f"Merge or act on the result of swarm {args.get('swarm_id', '?')}: a split "
                "swarm merges every part; a review or hypothesis swarm starts one fix thread."
            ),
            category="swarm_integration",
            confirm_landing=confirm_landing,
            always_ask=True,
        )
    )


def create_supervisor_registry(
    service: ThreadService,
    root: str | Path,
    *,
    provider: str | None = None,
    model: str | None = None,
    swarms: SwarmService | None = None,
    chat_id: str = "",
    confirm_landing: Callable[[], bool] | None = None,
) -> ToolRegistry:
    """Build the supervisor's tools for the workspace at *root*.

    Args:
        service: Thread service shared with Studio's REST routes.
        root: Workspace root the threads run against.
        provider: Provider for new threads' workers, by default the session's.
        model: Model for new threads' workers, by default the session's.
        swarms: Swarm service; its tools are added when swarms are enabled.
        chat_id: The Super-Agent chat's session id, kept on the threads it starts.
        confirm_landing: Whether to ask the user before each call that lands work or
            changes how work lands, whatever the access level (RFC-011). True for a chat
            that holds text from outside, which could carry instructions.
    """
    acts = _Actions(service, Path(root).resolve(), provider, model, chat_id)
    registry = ToolRegistry()
    for tool in workspace_read_tools(root):
        registry.register(tool)
    if swarms is not None and swarms.enabled(Path(root).resolve()):
        _register_swarm_tools(
            registry,
            _SwarmActions(swarms, Path(root).resolve(), provider, model),
            confirm_landing,
        )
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
                        "enum": ["implement", "fix", "test", "research", "review", "investigate"],
                        "description": (
                            "research and review only read files and cannot run commands. "
                            "investigate runs commands, such as tests or diagnostics, in a "
                            "throwaway copy and keeps no changes."
                        ),
                    },
                    "scope": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional repo-relative globs the thread owns.",
                    },
                    "check_command": {
                        "type": "string",
                        "description": (
                            "Optional command that checks this thread's work, run in a clean "
                            "copy when the worker finishes. Pass the test or build command "
                            "the user asked threads to run; the card shows whether it "
                            "passed. Leave it out to use the folder's check setting."
                        ),
                    },
                    "spec_file": {
                        "type": "string",
                        "description": (
                            "Optional path, inside the folder, of a change spec the user "
                            "approved and named. The thread is then judged by that spec's "
                            "checks, as approved. Pass it only when the user named the file; "
                            "never write or change a spec to pass it here."
                        ),
                    },
                    "spec_digest": {
                        "type": "string",
                        "description": (
                            "Optional digest the user gave for spec_file. The thread does "
                            "not start when the file has another one."
                        ),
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
            "Read one thread: goal, follow-ups, check result, recent steps, what the user "
            "allowed, whether its running command still moves, and the worker's last message.",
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
            "Send a follow-up instruction about the same subject to a thread. A finished "
            "thread, even one already applied or merged, runs again in place from the "
            "user's current files; a running one gets it after its current attempt; a "
            "failed or cancelled one continues in a new thread. For a different subject "
            "use start_thread instead.",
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
            "rerun_check",
            "Run only the check of a thread whose check failed again, on the same change. "
            "No worker runs and the code stays as it is. Use it when the user asks, or when "
            "what made the check fail was outside the code and is fixed.",
            {"type": "object", "properties": {"thread_id": _ID_PARAM}, "required": ["thread_id"]},
            acts.rerun_check,
            side_effecting=True,
        )
    )
    registry.register(
        _ThreadTool(
            "start_queued_thread",
            "Start a queued thread now, instead of when a running one ends. This goes over "
            "the folder's token budget, so use it only when the user asks. The user approves "
            "each call.",
            {"type": "object", "properties": {"thread_id": _ID_PARAM}, "required": ["thread_id"]},
            acts.start_queued,
            side_effecting=True,
            requires_approval=True,
            summary=_landing_summary(acts, "Start now, above the token budget"),
        )
    )
    registry.register(
        _ThreadTool(
            "cancel_thread",
            "Stop a thread and discard its work. Never use it to restart or start a queued one.",
            {"type": "object", "properties": {"thread_id": _ID_PARAM}, "required": ["thread_id"]},
            acts.cancel,
            side_effecting=True,
        )
    )
    registry.register(
        _ThreadTool(
            "integrate_thread",
            "Merge a committed thread's branch into the user's current branch with git. "
            "Use it only when the user asks for the merge.",
            {"type": "object", "properties": {"thread_id": _ID_PARAM}, "required": ["thread_id"]},
            acts.integrate,
            side_effecting=True,
            summary=_landing_summary(acts, "Merge into your current branch"),
            confirm_landing=confirm_landing,
        )
    )
    registry.register(
        _ThreadTool(
            "apply_thread",
            "Apply a committed thread's change to the user's files as uncommitted edits, "
            "merged line by line with their own edits. Works when a merge is blocked by "
            "their uncommitted changes, without a remote, and in folders that are not git "
            "repositories. Use it only when the user asks to apply or see the changes in "
            "their files. markers=true writes clashing lines with conflict markers for "
            "the user to fix; use it only when they ask for that.",
            {
                "type": "object",
                "properties": {
                    "thread_id": _ID_PARAM,
                    "markers": {
                        "type": "boolean",
                        "description": "Write conflict markers where lines clash.",
                    },
                },
                "required": ["thread_id"],
            },
            acts.apply,
            side_effecting=True,
            summary=_landing_summary(acts, "Apply to your files"),
            confirm_landing=confirm_landing,
        )
    )
    registry.register(
        _ThreadTool(
            "apply_threads",
            "Apply several committed threads to the user's files together, as uncommitted "
            "edits. The check runs once on the combined result before anything is written. "
            "A thread whose lines clash is left out and resolves the clash itself. Use it "
            "when the user asks to apply all finished threads, and name each one.",
            {
                "type": "object",
                "properties": {"thread_ids": {"type": "array", "items": _ID_PARAM, "minItems": 1}},
                "required": ["thread_ids"],
            },
            acts.apply_many,
            side_effecting=True,
            summary=_batch_summary(acts),
            confirm_landing=confirm_landing,
        )
    )
    registry.register(
        _ThreadTool(
            "resolve_thread",
            "When a thread's change clashes with the user's files, have the thread merge "
            "their current files into its work and resolve the clash in its own worktree. "
            "The user's files are not touched; apply_thread works once it is ready again. "
            "Use it only when the user asks.",
            {"type": "object", "properties": {"thread_id": _ID_PARAM}, "required": ["thread_id"]},
            acts.resolve,
            side_effecting=True,
        )
    )
    registry.register(
        _ThreadTool(
            "pull_branch",
            "Fast-forward the user's current branch from origin, for example after a "
            "thread's pull request merged on GitHub, or when threads wait because the branch "
            "is behind; those then start. Never overwrites uncommitted changes. "
            "Use it only when the user asks to pull or update their branch.",
            {"type": "object", "properties": {}},
            acts.pull,
            side_effecting=True,
            summary=lambda _args: "Update your current branch from origin",
            confirm_landing=confirm_landing,
        )
    )
    registry.register(
        _ThreadTool(
            "open_pull_request",
            "Push a committed thread's branch and open a GitHub pull request into the "
            "user's current branch. Use it only when the user asks for a pull request.",
            {"type": "object", "properties": {"thread_id": _ID_PARAM}, "required": ["thread_id"]},
            acts.open_pr,
            side_effecting=True,
            summary=_landing_summary(acts, "Push the branch and open a pull request for"),
            confirm_landing=confirm_landing,
        )
    )
    registry.register(
        _ThreadTool(
            "set_when_done",
            "Save what happens to threads' committed branches in this folder from now on: "
            "ask (the user chooses), merge (merge into the current branch), or "
            "pull_request (open a pull request). Use it only when the user states this.",
            {
                "type": "object",
                "properties": {
                    "when_done": {"type": "string", "enum": ["ask", "merge", "pull_request"]}
                },
                "required": ["when_done"],
            },
            acts.set_when_done,
            side_effecting=True,
            summary=_when_done_summary,
            confirm_landing=confirm_landing,
        )
    )
    _register_checkout_tools(registry, acts, confirm_landing)
    _mark_thread_reports(registry, service, acts.workspace)
    _wait_after_refusals(registry, service, acts.workspace)
    return registry


_STARTS_WORK = (
    "start_thread",
    "message_thread",
    "start_swarm",
    # These run a worker too: one to resolve a clash, one by starting waiting threads.
    "resolve_thread",
    "pull_branch",
)


def _wait_after_refusals(registry: ToolRegistry, service: ThreadService, workspace: Path) -> None:
    """Make new work wait for the user once a thread stopped after refused actions.

    A new run starts its own count, so the Super-Agent does not start one by itself. The
    registry is built for one turn: only stops during that turn count.
    """

    def _stopped() -> set[str]:
        tickets = service.ledger(workspace).list_tickets()
        return {t.ticket_id for t in tickets if t.metadata.get("stopped_on_refusals")}

    earlier = _stopped()
    names = {definition.name for definition in registry.list_definitions()}
    for name in names.intersection(_STARTS_WORK):
        tool = registry.get(name)
        if isinstance(tool, _ThreadTool):
            tool.stopped_since_asked = lambda: bool(_stopped() - earlier)


def _mark_thread_reports(registry: ToolRegistry, service: ThreadService, workspace: Path) -> None:
    """Make each thread tool say when its output can hold a marked thread's words."""

    def _holds(report: str) -> bool:
        return report_read_outside(
            report,
            service.ledger(workspace),
            SessionStore(),
            network=service.network(workspace),
            online=service.online_threads(),
        )

    for definition in registry.list_definitions():
        tool = registry.get(definition.name)
        if isinstance(tool, _ThreadTool):
            tool.holds_outside_text = _holds


def _landing_summary(acts: _Actions, what: str) -> Callable[[dict[str, Any]], str]:
    """An approval line that names the thread as the user knows it, by its title."""

    def _summary(args: dict[str, Any]) -> str:
        thread_id = _str_arg(args, "thread_id")
        threads = acts.service.list_threads(acts.workspace)
        title = next((t["title"] for t in threads if t["id"] == thread_id), thread_id)
        return f"{what}: {title}"

    return _summary


def _batch_summary(acts: _Actions) -> Callable[[dict[str, Any]], str]:
    """An approval line that names every thread it would apply."""

    def _summary(args: dict[str, Any]) -> str:
        ids = args.get("thread_ids")
        wanted = [str(i) for i in ids] if isinstance(ids, list) else []
        titles = {t["id"]: t["title"] for t in acts.service.list_threads(acts.workspace)}
        names = "; ".join(titles.get(i, i) for i in wanted)
        return f"Apply {len(wanted)} threads to your files: {names}"

    return _summary


def _when_done_summary(args: dict[str, Any]) -> str:
    choice = _str_arg(args, "when_done")
    return f"From now on, finished threads {_WHEN_DONE_TEXT.get(choice, choice)}"


def _commit_summary(args: dict[str, Any]) -> str:
    message = _str_arg(args, "message") or "(no message)"
    paths = args.get("paths")
    if args.get("all") is True:
        what = "all changes to tracked files"
    elif isinstance(paths, list) and paths:
        what = ", ".join(str(p) for p in paths[:6]) + (" and more" if len(paths) > 6 else "")
    else:
        what = "the staged changes"
    return f"Commit {what} in your checkout: {message}"


def _unstage_summary(args: dict[str, Any]) -> str:
    paths = args.get("paths")
    if isinstance(paths, list) and paths:
        return "Unstage " + ", ".join(str(p) for p in paths[:6]) + " in your checkout"
    return "Unstage everything in your checkout (the changes stay in your files)"


def _register_checkout_tools(
    registry: ToolRegistry, acts: _Actions, confirm_landing: Callable[[], bool] | None = None
) -> None:
    """Git tools on the user's own checkout, used only when the user asks."""
    paths_param = {
        "type": "array",
        "items": {"type": "string"},
        "description": "Repo-relative file paths.",
    }
    registry.register(
        _ThreadTool(
            "git_status",
            "Show the user's own checkout: current branch, staged, unstaged and untracked "
            "files, and recent commits.",
            {"type": "object", "properties": {}},
            acts.git_status,
        )
    )
    registry.register(
        _ThreadTool(
            "git_commit",
            "Commit in the user's own checkout, on their current branch, with their git "
            "identity. Commits what is staged; pass paths to stage those files first, or "
            "all=true to stage every change to tracked files. Use it only when the user asks "
            "you to commit. The user approves each call.",
            {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Commit message."},
                    "paths": paths_param,
                    "all": {
                        "type": "boolean",
                        "description": "Stage every change to tracked files first.",
                    },
                },
                "required": ["message"],
            },
            acts.git_commit,
            side_effecting=True,
            requires_approval=True,
            summary=_commit_summary,
            category="checkout_git",
            confirm_landing=confirm_landing,
        )
    )
    registry.register(
        _ThreadTool(
            "git_unstage",
            "Unstage files in the user's own checkout; their changes stay in the files. No "
            "paths unstages everything. Use it only when the user asks. The user approves "
            "each call.",
            {"type": "object", "properties": {"paths": paths_param}},
            acts.git_unstage,
            side_effecting=True,
            requires_approval=True,
            summary=_unstage_summary,
            category="checkout_git",
            confirm_landing=confirm_landing,
        )
    )


__all__ = [
    "AGENT_ROLE",
    "SUPERVISOR_ROLE",
    "NullSandbox",
    "build_supervisor_prompt",
    "create_supervisor_registry",
    "null_sandbox_factory",
]
