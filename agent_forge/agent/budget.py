"""Core budget and cooperative cancellation policies for agent runs."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_T = TypeVar("_T")

VALID_BUDGET_ACTIONS = frozenset({"timeout", "pause"})


@dataclass(frozen=True)
class BudgetDecision:
    """Outcome of evaluating token, cost, and time budgets."""

    exceeded: bool
    dimension: str
    current: float
    limit: float
    action: str
    reason: str = ""


class BudgetPolicy:
    """Evaluate token, cost, and elapsed-time limits against an action policy."""

    def __init__(
        self,
        *,
        max_tokens: int,
        max_cost_usd: float | None = None,
        max_duration_seconds: float | None = None,
        on_exceed: str = "timeout",
    ) -> None:
        normalized = on_exceed.strip().lower()
        if normalized not in VALID_BUDGET_ACTIONS:
            allowed = ", ".join(sorted(VALID_BUDGET_ACTIONS))
            msg = f"Invalid budget action '{on_exceed}'. Expected one of: {allowed}"
            raise ValueError(msg)
        self.max_tokens = max_tokens
        self.max_cost_usd = max_cost_usd
        self.max_duration_seconds = max_duration_seconds
        self.on_exceed = normalized

    def evaluate(
        self,
        *,
        total_tokens: int,
        total_cost_usd: float,
        elapsed_seconds: float,
    ) -> BudgetDecision:
        """Check configured limits and return the first violated dimension if any."""
        if self.max_tokens > 0 and total_tokens > self.max_tokens:
            return BudgetDecision(
                exceeded=True,
                dimension="tokens",
                current=float(total_tokens),
                limit=float(self.max_tokens),
                action=self.on_exceed,
                reason="Token budget exceeded",
            )
        if (
            self.max_cost_usd is not None
            and self.max_cost_usd > 0
            and total_cost_usd > self.max_cost_usd
        ):
            return BudgetDecision(
                exceeded=True,
                dimension="cost",
                current=total_cost_usd,
                limit=self.max_cost_usd,
                action=self.on_exceed,
                reason=f"Cost budget exceeded (${total_cost_usd:.4f} > ${self.max_cost_usd:.4f})",
            )
        if (
            self.max_duration_seconds is not None
            and self.max_duration_seconds > 0
            and elapsed_seconds > self.max_duration_seconds
        ):
            return BudgetDecision(
                exceeded=True,
                dimension="time",
                current=elapsed_seconds,
                limit=self.max_duration_seconds,
                action=self.on_exceed,
                reason=(
                    f"Time budget exceeded ({elapsed_seconds:.1f}s > "
                    f"{self.max_duration_seconds:.1f}s)"
                ),
            )
        return BudgetDecision(
            exceeded=False,
            dimension="",
            current=0.0,
            limit=0.0,
            action="continue",
        )


class CancellationToken:
    """Cooperative cancellation and recoverable pause signal checked between loop steps."""

    def __init__(self) -> None:
        self._cancelled = False
        self._interrupted = False
        self._reason = ""
        self._listeners: list[Callable[[], None]] = []

    def cancel(
        self,
        reason: str = "Cancelled by operator",
        *,
        recoverable: bool = False,
    ) -> None:
        """Mark the token for cancellation or recoverable interruption."""
        self._reason = reason
        if recoverable:
            self._interrupted = True
            self._cancelled = False
        else:
            self._cancelled = True
            self._interrupted = False
        for listener in list(self._listeners):
            listener()

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call ``listener`` when a stop is requested; return a function that removes it."""
        self._listeners.append(listener)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return remove

    def interrupt(self, reason: str = "Interrupted by operator") -> None:
        """Mark the token as a recoverable pause request."""
        self.cancel(reason, recoverable=True)

    @property
    def is_cancelled(self) -> bool:
        """Return whether terminal cancellation has been requested."""
        return self._cancelled

    @property
    def is_interrupted(self) -> bool:
        """Return whether a recoverable interruption has been requested."""
        return self._interrupted

    @property
    def is_stop_requested(self) -> bool:
        """Return whether either terminal cancellation or recoverable interruption was requested."""
        return self._cancelled or self._interrupted

    @property
    def reason(self) -> str:
        """Reason recorded when cancelled or interrupted."""
        return self._reason


#: How long a cancelled step may take to clean up before it is left behind.
_SETTLE_SECONDS = 10.0


class StopRequested(Exception):  # noqa: N818 - a signal, not an error
    """Raised by :func:`await_unless_stopped` when the token asked the run to stop."""


async def await_unless_stopped(
    awaitable: Awaitable[_T], token: CancellationToken | None, *, grace_seconds: float = 0.0
) -> _T:
    """Await ``awaitable``, ending it as soon as ``token`` requests a stop.

    Cooperative checks between loop steps cannot interrupt a step that waits: a
    hung model call or a long build would keep Stop pending until it ends by
    itself. The step is cancelled and gets a moment to clean up, so a sandbox
    command has killed its processes when this returns.

    Args:
        awaitable: The step to run.
        token: The run's cancellation token, or ``None`` to just await.
        grace_seconds: How long the step may still finish by itself after a stop,
            for a step that is worse half done, such as writing a file.

    Returns:
        The step's result.

    Raises:
        StopRequested: The token requested a stop before the step finished.
    """
    if token is None:
        return await awaitable
    if token.is_stop_requested:
        if asyncio.iscoroutine(awaitable):
            awaitable.close()
        raise StopRequested(token.reason)
    task = asyncio.ensure_future(awaitable)
    try:
        await _until_done_or_stopped(task, token)
        if not task.done() and grace_seconds > 0:
            await asyncio.wait({task}, timeout=grace_seconds)
    except asyncio.CancelledError:
        await _cancel_and_settle(task)
        raise
    if task.done():
        return task.result()
    await _cancel_and_settle(task)
    raise StopRequested(token.reason)


async def _until_done_or_stopped(task: asyncio.Future[Any], token: CancellationToken) -> None:
    """Return when *task* is done or *token* requests a stop, whichever comes first."""
    loop = asyncio.get_running_loop()
    stopped = loop.create_future()

    def settle() -> None:
        if not stopped.done():
            stopped.set_result(None)

    def on_stop() -> None:
        loop.call_soon_threadsafe(settle)

    remove = token.add_listener(on_stop)
    try:
        await asyncio.wait({task, stopped}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        remove()
        stopped.cancel()


async def _cancel_and_settle(task: asyncio.Future[Any]) -> None:
    """Cancel *task* and wait, for a bounded time, until its cleanup is done."""
    task.cancel()
    await asyncio.wait({task}, timeout=_SETTLE_SECONDS)
    if task.done() and not task.cancelled():
        task.exception()  # read it, or asyncio reports it as never retrieved


async def stop_on_cancel(run: Callable[[CancellationToken], Awaitable[_T]], reason: str) -> _T:
    """Run ``run(token)``; when the caller is cancelled, stop it through the token.

    A plain task cancel cuts a run wherever it stands. Through the token it ends
    as it does for Stop in a chat: the running command is killed and its output
    so far is recorded.

    Raises:
        asyncio.CancelledError: The caller was cancelled, once the run has ended.
    """
    token = CancellationToken()
    task = asyncio.ensure_future(run(token))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if not task.done():
            token.cancel(reason)
            try:
                await asyncio.wait({task}, timeout=_SETTLE_SECONDS)
            finally:
                if not task.done():
                    await _cancel_and_settle(task)
        if not task.cancelled():
            task.exception()
        raise
