"""Let a running Super-Agent thread ask the user to reach named hosts (ADR-055).

A thread's worker calls ``request_host_access``. The approval gate passes the
request to :meth:`ThreadNetworkMixin.ask_host_access`, which shows it on the
thread and waits for the user's answer in Studio. Only the user answers: the
Super-Agent chat has no tool for it. No answer in time counts as a decline.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from typing import TYPE_CHECKING, Any

from agent_forge.super_agent.super_thread_state import ThreadError, _short, _ThreadServiceState
from agent_forge.tools.sandbox_permission import HOST_ACCESS_CATEGORY, requested_thread_hosts

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable
    from pathlib import Path

    from agent_forge.agent.approvals import ApprovalRequest

HOST_REQUEST_TIMEOUT_SECONDS = 600.0
"""How long a thread waits for an answer before its request counts as declined."""


class ThreadNetworkMixin(_ThreadServiceState):
    """Show a thread's host request to the user and pass the answer back."""

    _host_request_timeout: float = HOST_REQUEST_TIMEOUT_SECONDS

    def host_approver(self, ticket_id: str) -> Callable[[ApprovalRequest], Awaitable[bool]]:
        """The approval callback for one thread's dispatch."""

        async def _ask(request: ApprovalRequest) -> bool:
            return await self.ask_host_access(ticket_id, request)

        return _ask

    def online_threads(self) -> frozenset[str]:
        """The threads whose current run can reach hosts, whatever the setting is now."""
        return frozenset(tid for tid, rt in self._runtime.items() if rt.can_reach_hosts)

    async def ask_host_access(self, ticket_id: str, request: ApprovalRequest) -> bool:
        """Show *request* on the thread and wait for the user's answer.

        Returns:
            ``True`` only when the user allowed it. Any other category, a second
            open request, an invalid host, a timeout, or a cancelled run returns
            ``False``.
        """
        if request.category != HOST_ACCESS_CATEGORY:
            return False
        rt = self._rt(ticket_id)
        if rt.host_answer is not None and not rt.host_answer.done():
            return False
        try:
            hosts = requested_thread_hosts(request.arguments)
        except ValueError:
            return False
        # The worker wrote it: control characters could redraw the hosts in a terminal.
        said = str(request.arguments.get("reason", ""))
        reason = _short("".join(c if c.isprintable() else " " for c in said), 300)
        answer: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        rt.host_request = {
            "id": uuid.uuid4().hex[:12],
            # In full: these are exactly the hosts that an answer covers.
            "hosts": list(hosts),
            "reason": reason,
            "asked_at": time.time(),
            "expires_at": time.time() + self._host_request_timeout,
        }
        rt.host_answer = answer
        rt.add("blocked", f"Asks to reach {', '.join(rt.host_request['hosts'])}")
        self._changed.set()
        allowed = False
        try:
            allowed = await asyncio.wait_for(
                asyncio.shield(answer), timeout=self._host_request_timeout
            )
        except TimeoutError:
            rt.add("state", "No answer in time, so the host request was declined")
        finally:
            if not answer.done():
                answer.cancel()
            rt.host_request = None
            rt.host_answer = None
            self._changed.set()
        rt.host_refused = rt.host_refused or not allowed
        return allowed

    async def answer_host_request(
        self, root: Path, ticket_id: str, *, allow: bool, request_id: str = ""
    ) -> dict[str, Any]:
        """Allow or decline the thread's open host request.

        Args:
            root: The workspace folder.
            ticket_id: The thread asking.
            allow: The user's answer.
            request_id: The request the user saw; a different open request is refused,
                so an answer never covers a request the user did not see.

        Raises:
            ThreadError: The thread has no open request, or it is not the one answered.
        """
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        rt = self._rt(ticket.ticket_id)
        pending, answer = rt.host_request, rt.host_answer
        if pending is None or answer is None or answer.done():
            raise ThreadError("This thread is not waiting for a network answer.", status_code=409)
        if request_id and request_id != pending["id"]:
            raise ThreadError("That request was replaced. Check the new one.", status_code=409)
        hosts = ", ".join(pending["hosts"])
        (rt.allowed_hosts if allow else rt.declined_hosts).extend(pending["hosts"])
        rt.add(
            "state",
            f"You allowed {hosts} until this run ends" if allow else f"You declined {hosts}",
        )
        with contextlib.suppress(asyncio.InvalidStateError):
            answer.set_result(allow)
        # Answered: the summary below must not show the request as still open.
        rt.host_request = None
        self._changed.set()
        return self._summary(ticket)


_SETTLED = frozenset({"needs_you", "failed", "ready", "answered"})
"""Statuses of a thread that ended its run and may run again."""

_SETTING_NAME = "thread network"
"""What a worker calls the setting when it reports a missing download, lowercase."""


def lacked_network(rt: Any, status: str, reports: Iterable[str]) -> bool:
    """Whether a thread that stopped went without a download it wanted.

    Args:
        rt: The thread's live state, or ``None`` after a restart.
        status: The status its card shows.
        reports: What the worker reported and why the thread stopped.

    Returns:
        ``True`` when a host it asked for was refused, or its report names the
        Thread network setting.
    """
    if status not in _SETTLED:
        return False
    if rt is not None and rt.host_refused:
        return True
    return any(_SETTING_NAME in report.lower() for report in reports)


def host_request_view(rt: Any) -> dict[str, Any] | None:
    """The open host request for a thread summary, or ``None``."""
    pending = getattr(rt, "host_request", None) if rt is not None else None
    return dict(pending) if pending else None
