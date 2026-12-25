"""The terminal's ``/super`` and ``/threads``: arguments, wording and live lines.

Threads and the Super-Agent's turn are in :mod:`agent_forge.super_agent`, shared
with Studio (RFC-013).
"""

from __future__ import annotations

import asyncio
import contextlib
import textwrap
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.agent.access import AccessState, access_gate
from agent_forge.agent.approvals import ApprovalRequest
from agent_forge.agent.budget import CancellationToken
from agent_forge.agent.chat_cost import format_usd
from agent_forge.agent.runner import build_agent_config
from agent_forge.agent.session import SessionStore
from agent_forge.connections import ConnectionOptions
from agent_forge.orchestration.super_agent_store import load_ticket_diff_files
from agent_forge.outside_text import mark_outside_text
from agent_forge.super_agent.shadow_repo import thread_root
from agent_forge.super_agent.super_dispatch import run_admitted_tickets
from agent_forge.super_agent.super_thread_state import ThreadError, ThreadSignInError
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.super_agent.turn import run_super_agent_turn, super_agent_approval_mode
from agent_forge.super_agent.turn_roles import (
    AGENT_ROLE,
    SUPERVISOR_ROLE,
    keep_supervisor_categories,
    keep_turn_role,
    supervisor_categories,
)
from agent_forge.tools.sandbox_permission import HOST_ACCESS_CATEGORY

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from agent_forge.agent.access import AccessAnswer
    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.models import AgentRun
    from agent_forge.agent.session import DevSession
    from agent_forge.config import ForgeConfig
    from agent_forge.connections.github_sign_in import SignInOffer, SignInSource
    from agent_forge.orchestration.events import EventBus
    from agent_forge.super_agent.super_dispatch import DispatchFn, DispatchRequest, DispatchResult
    from agent_forge.super_agent.thread_pr_text import PullRequestText

    Ask = Callable[[ApprovalRequest], Awaitable[AccessAnswer]]

USAGE = """Usage:
  /threads                       List the Super-Agent's threads
  /threads <id>                  Show one: its result, files and last messages
  /threads <id> diff             Show its change
  /threads <id> apply            Put its change in your files, not committed
  /threads <id> merge | pr       Merge its branch, or open a pull request
  /threads <id> say <text>       Send it a follow-up; it runs again
  /threads <id> unsay [<text>]   Remove a message that still waits, or all of them
  /threads <id> run | stop       Let a waiting thread run, or stop one
  /threads <id> check            Run only its failed check again, on the same change
  /threads <id> earlier          Go back to its earlier finished work after a failed rerun
  /threads update                Update your branch; threads that wait for it start
  /threads <id> allow | decline  Answer its request to reach a host"""

_WORKING = frozenset({"queued", "running", "checking"})
_LANDABLE = frozenset({"ready", "conflict"})
_SHOWN_MESSAGES = 6
_POLL_SECONDS = 2.0


@dataclass(frozen=True)
class PullRequestAsker:
    """What a person decides about a pull request before it is opened.

    Attributes:
        confirm: Shows what it would say, and returns whether to open it.
        sign_in: Asks how to sign in to GitHub: the way and a pasted token, or
            ``None`` for no.
    """

    confirm: Callable[[PullRequestText], Awaitable[bool]]
    sign_in: Callable[[SignInOffer], Awaitable[tuple[SignInSource, str] | None]]


class ChatThreads:
    """One folder's threads, as the terminal lists, steers and announces them.

    Args:
        folder: The user's folder.
        cfg: The chat's configuration; workers use it too.
        say: Prints one status line.
        dispatch_fn: Runs workers. Tests pass a fake.
        ask_pr: Asks before a pull request is opened. ``None`` when nobody can answer.
    """

    def __init__(
        self,
        folder: str,
        cfg: ForgeConfig,
        *,
        say: Callable[[str], None],
        dispatch_fn: DispatchFn | None = None,
        ask_pr: PullRequestAsker | None = None,
    ) -> None:
        self._ask_pr = ask_pr
        self._folder = Path(folder)
        self._cfg = cfg
        self._say = say
        self.service = ThreadService(
            dispatch_fn=dispatch_fn or self._dispatch,
            config_loader=lambda: self._cfg,
            session_store=SessionStore(),
        )
        self._watcher: asyncio.Task[None] | None = None
        #: What was last said about each thread, so a line prints once.
        self._said: dict[str, tuple[str, str]] = {}
        #: The host request the person has seen, by thread: an answer covers only that one.
        self._seen_requests: dict[str, str] = {}
        #: Held while a command prints its own result.
        self._printing = asyncio.Lock()

    async def _dispatch(self, request: DispatchRequest) -> DispatchResult:
        return await run_admitted_tickets(request, config=self._cfg)

    async def root(self) -> Path:
        """The repository the threads run on."""
        return await asyncio.to_thread(thread_root, self._folder)

    # -- live lines ------------------------------------------------------

    async def follow(self) -> None:
        """Start printing a line when a thread finishes or needs the person."""
        if self._watcher is not None and not self._watcher.done():
            return
        root = await self.root()
        for item in await asyncio.to_thread(self.service.list_threads, root):
            self._said[item["id"]] = _news(item)
        self._watcher = asyncio.create_task(self._watch(root))

    async def _watch(self, root: Path) -> None:
        while True:
            running = self.service.live_count > 0
            changed = await self.service.changed(timeout_seconds=_POLL_SECONDS)
            if running or changed:
                with contextlib.suppress(OSError, ValueError):
                    await self.announce(root)

    async def announce(self, root: Path) -> None:
        """Print a line for each thread whose status is new and needs no more waiting."""
        async with self._printing:
            for item in await asyncio.to_thread(self.service.list_threads, root):
                news = _news(item)
                if self._said.get(item["id"]) == news:
                    continue
                self._said[item["id"]] = news
                if item["status"] not in _WORKING:
                    self._saw(item)
                    self._say(f"  [thread {item['id']}] {_headline(item)}\n    {_next_step(item)}")

    def _saw(self, item: dict[str, Any]) -> None:
        request = item.get("host_request")
        if request:
            self._seen_requests[item["id"]] = str(request["id"])

    # -- /threads --------------------------------------------------------

    async def command(self, text: str) -> str:
        """Run ``/threads`` with *text* after it, and return what to print."""
        words = text.split(None, 2)
        root = await self.root()
        try:
            if not words:
                return self._list(await asyncio.to_thread(self.service.list_threads, root))
            if text.strip().lower() == "update":
                await self.follow()
                return await self.service.pull(root)
            thread_id = await self._find(root, words[0])
            action = words[1].lower() if len(words) > 1 else "show"
            note = words[2] if len(words) > 2 else ""
            await self.follow()
            async with self._printing:
                return await self._act(root, thread_id, action, note)
        except ThreadError as exc:
            return str(exc)

    async def _find(self, root: Path, given: str) -> str:
        threads = await asyncio.to_thread(self.service.list_threads, root)
        wanted = given.lower().removeprefix("tkt-")
        found = [t["id"] for t in threads if t["id"].removeprefix("tkt-").startswith(wanted)]
        if len(found) == 1:
            return str(found[0])
        if not found:
            raise ThreadError(f"No thread {given}. /threads lists them.")
        raise ThreadError(f"Several threads start with {given}: {', '.join(found)}.")

    async def _act(self, root: Path, thread_id: str, action: str, note: str) -> str:
        service = self.service
        if action == "show":
            return await asyncio.to_thread(self._show, root, thread_id)
        if action == "diff":
            ticket = service.ledger(root).get_ticket(thread_id)
            change = await asyncio.to_thread(load_ticket_diff_files, root, ticket)
            return str(change["patch"]).rstrip() or "This thread has no change to show."
        actions: dict[str, Callable[[], Awaitable[dict[str, Any]]]] = {
            "apply": lambda: service.apply_thread(root, thread_id),
            "merge": lambda: service.integrate_thread(root, thread_id),
            "pr": lambda: self._open_pr(root, thread_id),
            "say": lambda: service.message_thread(root, thread_id, note),
            "unsay": lambda: service.withdraw_message(root, thread_id, note),
            "run": lambda: service.approve_thread(root, thread_id),
            "check": lambda: service.recheck_thread(root, thread_id),
            "stop": lambda: service.cancel_thread(root, thread_id),
            "earlier": lambda: service.use_earlier_result(root, thread_id),
            "allow": lambda: self._answer_host(root, thread_id, allow=True),
            "decline": lambda: self._answer_host(root, thread_id, allow=False),
        }
        if action not in actions:
            return USAGE
        answers_host = action in ("allow", "decline")
        shown = self.service.detail(root, thread_id)["host_request"] if answers_host else None
        item = await actions[action]()
        self._said[item["id"]] = _news(item)
        if shown:
            answered = "Allowed" if action == "allow" else "Declined"
            return f"[thread {item['id']}] {answered} for this run: {', '.join(shown['hosts'])}"
        blocked = item.get("integration") or {}
        if action in ("apply", "merge") and blocked.get("detail"):
            return f"Nothing changed: {blocked['detail']}"
        if action == "pr":
            return f"Pull request: {item['pr_url']}"
        return f"[thread {item['id']}] {_headline(item)}"

    async def _open_pr(self, root: Path, thread_id: str) -> dict[str, Any]:
        if self._ask_pr is not None:
            text = await self.service.pull_request_text(root, thread_id)
            if not await self._ask_pr.confirm(text):
                raise ThreadError("No pull request was opened.")
        try:
            return await self.service.open_thread_pr(root, thread_id)
        except ThreadSignInError as exc:
            if self._ask_pr is None:
                raise ThreadError(
                    f"{exc} Run 'agent-forge auth login github', then try again."
                ) from exc
            self._say(str(exc))
            answer = await self._ask_pr.sign_in(exc.offer)
            if answer is None:
                raise ThreadError("No pull request: you are not signed in to GitHub.") from exc
            source, token = answer
            return await self.service.sign_in_and_open_pr(
                root, thread_id, source=source, token=token
            )

    async def _answer_host(self, root: Path, thread_id: str, *, allow: bool) -> dict[str, Any]:
        seen = self._seen_requests.get(thread_id)
        if seen is None:
            raise ThreadError(f"See the request first: /threads {thread_id}")
        return await self.service.answer_host_request(root, thread_id, allow=allow, request_id=seen)

    def _list(self, threads: list[dict[str, Any]]) -> str:
        if not threads:
            return "No threads yet. /super <request> asks the Super-Agent to start some."
        lines = ["Threads, newest first (/threads <id> shows one):"]
        for item in threads:
            self._saw(item)
            cost = f" · {format_usd(item['cost_usd'])}" if item["cost_usd"] else ""
            lines.append(f"  {item['id']}  {_headline(item)}{cost}")
        return "\n".join(lines)

    def _show(self, root: Path, thread_id: str) -> str:
        item = self.service.detail(root, thread_id)
        self._saw(item)
        lines = [f"{item['id']}  {_headline(item)}"]
        if item["current_step"]:
            lines.append(f"  Now: {item['current_step']}")
        if item["step_progress"]:
            lines.append(f"  {item['step_progress']}")
        if item["step_output"]:
            lines.append(textwrap.indent(item["step_output"], "    "))
        if item["verification_summary"]:
            lines.append(f"  Check: {item['verification_summary']}")
        if item["has_diff"]:
            ticket = self.service.ledger(root).get_ticket(thread_id)
            files = [row["path"] for row in load_ticket_diff_files(root, ticket)["files"]]
            lines.append(f"  Files: {', '.join(files) or 'none'}")
        if item["pr_url"]:
            lines.append(f"  Pull request: {item['pr_url']}")
        lines += [f"  Problem: {problem['detail']}" for problem in item["problems"]]
        said = [row for row in item["conversation"] if row["role"] in ("user", "assistant")]
        if said:
            lines.append("  Last messages:")
            for row in said[-_SHOWN_MESSAGES:]:
                who = "worker" if row["role"] == "assistant" else "asked"
                text = textwrap.indent(row["text"], "      ").lstrip()
                lines.append(f"    {who}: {text}")
        lines += [f"  Waiting to deliver: {note}" for note in item["pending_notes"]]
        lines.append(f"  {_next_step(item)}")
        return "\n".join(lines)

    # -- leaving ---------------------------------------------------------

    async def leave(self, wait: Callable[[int], Awaitable[bool]] | None, ask: Ask | None) -> None:
        """Wait for running threads or stop them, as the person says.

        Args:
            wait: Asks whether to wait for that many threads. ``None`` waits.
            ask: Asks about a host request meanwhile. ``None`` declines it.
        """
        count = self.service.live_count
        if not count or (wait is not None and not await wait(count)):
            return
        root = await self.root()
        self._say(f"Waiting for {_threads(count)}. Ctrl+C stops them.")
        while self.service.live_count:
            await self.announce(root)
            for item in await asyncio.to_thread(self.service.list_threads, root):
                if item["host_request"]:
                    await self._ask_host(root, item, ask)
            await self.service.changed(timeout_seconds=_POLL_SECONDS)
        await self.announce(root)

    async def _ask_host(self, root: Path, item: dict[str, Any], ask: Ask | None) -> None:
        request = item["host_request"]
        allow = False
        if ask is not None:
            answer = await ask(
                ApprovalRequest(
                    tool_name=f"thread {item['id']}",
                    arguments={"hosts": request["hosts"]},
                    category=HOST_ACCESS_CATEGORY,
                    reason=item["detail"],
                )
            )
            allow = answer.approved
        # The run may have ended, or the request expired, while the person read it.
        with contextlib.suppress(ThreadError):
            await self.service.answer_host_request(
                root, item["id"], allow=allow, request_id=str(request["id"])
            )

    async def aclose(self) -> None:
        """Stop the live lines and any thread still running."""
        if self._watcher is not None:
            self._watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watcher
            self._watcher = None
        await self.service.aclose()


async def super_turn(
    prompt: str,
    dev: DevSession,
    cfg: ForgeConfig,
    threads: ChatThreads,
    *,
    api_key: str,
    provider_factory: Any,
    access: AccessState | None,
    approval_mode: str,
    ask: Ask | None,
    save: Callable[[], object],
    budget_left: float | None,
    event_bus: EventBus,
    cancellation_token: CancellationToken | None,
) -> AgentRun:
    """Run one Super-Agent turn in the terminal chat and record who took it."""
    await threads.follow()
    agent_cfg = build_agent_config(cfg, dev.provider, repo_path=dev.repo_path, interactive=True)
    agent_cfg.model = dev.model or agent_cfg.model
    caps = [cap for cap in (agent_cfg.max_cost_usd, budget_left) if cap is not None]
    agent_cfg.max_cost_usd = min(caps, default=None)
    role = SUPERVISOR_ROLE if dev.metadata.get("role") == SUPERVISOR_ROLE else AGENT_ROLE
    run = await run_super_agent_turn(
        prompt,
        dev,
        cfg,
        agent_cfg,
        dev.provider,
        api_key,
        folder=dev.repo_path,
        chat_id=dev.id,
        default_role=role,
        threads=threads.service,
        swarms=None,
        full_access=access is not None and access.level == "full",
        separate_copy=False,
        provider_factory=provider_factory,
        event_bus=event_bus,
        approval_gate=_gate(dev, access, approval_mode, ask, save),
        cancellation_token=cancellation_token or CancellationToken(),
        connections=ConnectionOptions(
            project_dir=dev.repo_path, on_outside_text=partial(mark_outside_text, dev)
        ),
    )
    keep_turn_role(dev, SUPERVISOR_ROLE)
    return run


def _gate(
    dev: DevSession,
    access: AccessState | None,
    approval_mode: str,
    ask: Ask | None,
    save: Callable[[], object],
) -> ApprovalGate:
    """The turn's gate. Its "always allow" answers are kept apart from the Agent's."""
    categories = supervisor_categories(dev)

    def _remembered() -> None:
        keep_supervisor_categories(dev, categories)
        save()

    return access_gate(
        ask,
        # No level picked: "boundary" allows nothing by itself.
        level=lambda: access.level if access is not None else "boundary",
        work_dir=dev.repo_path,
        reversible=False,
        categories=categories,
        patterns=[],
        mode=super_agent_approval_mode(access.approval_mode if access else approval_mode),
        on_remember=_remembered,
    )


def _threads(count: int) -> str:
    return "1 thread" if count == 1 else f"{count} threads"


def _news(item: dict[str, Any]) -> tuple[str, str]:
    request = item.get("host_request") or {}
    return str(item["status"]), str(request.get("id") or "")


def _headline(item: dict[str, Any]) -> str:
    status = str(item["status"]).replace("_", " ")
    if item["status"] == "ready":
        status += ", checked" if item["checked"] else ", not checked"
    detail = f": {item['detail']}" if item["detail"] else ""
    return f"[{status}] {item['title']}{detail}"


def _next_step(item: dict[str, Any]) -> str:
    """The commands that make sense for a thread now."""
    command = f"/threads {item['id']}"
    if item.get("host_request"):
        return f"Next: {command} allow, or decline"
    if item.get("behind"):
        return f"Next: /threads update, or {command} run to start anyway"
    if item.get("earlier_result"):
        return f"Next: {command} earlier, to go back to its finished work, or say <text>"
    if item.get("can_recheck"):
        return f"Next: {command} check, to run only the check again, run, to let it fix the change"
    if item["status"] in _LANDABLE:
        return f"Next: {command} diff, apply, merge, pr or say <text>"
    if item["status"] == "needs_you":
        return f"Next: {command} run, say <text> or stop"
    if item["live"]:
        return f"Next: {command} say <text> or stop"
    return f"Next: {command} say <text>"
