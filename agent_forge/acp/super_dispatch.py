"""Background runner that lets Studio dispatch admitted Super-Agent tickets.

Routing a goal only plans and admits tickets. Workers run when the client asks
for a dispatch, which starts :meth:`SuperAgentDispatcher.run_until_idle` as a
background task. Studio polls ``GET /workspace/super/state`` and reads the
``dispatch`` block this runner serializes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_forge.config import load_config
from agent_forge.orchestration.super_agent_store import load_super_ledger

if TYPE_CHECKING:
    from pathlib import Path

_logger = logging.getLogger(__name__)

DispatchResult = dict[str, list[str]]
"""Ticket ids grouped by outcome: ``ready_for_review``, ``integrated``, ``blocked``, ``failed``."""


@dataclass(frozen=True)
class DispatchRequest:
    """What a Studio dispatch runs: the workspace and optional worker overrides."""

    root: Path
    provider: str | None = None
    model: str | None = None
    verify_command: str | None = None


DispatchFn = Callable[[DispatchRequest], Awaitable[DispatchResult]]
"""Runs the ready tickets described by a :class:`DispatchRequest`."""


async def run_admitted_tickets(request: DispatchRequest) -> DispatchResult:
    """Run every ready ticket in the workspace ledger with real subagent workers.

    Studio reviews before it merges, so verified tickets stop at
    ``ready_for_review`` instead of integrating automatically.

    Args:
        request: Workspace root plus optional provider, model, and verify command.

    Returns:
        Ticket ids grouped by outcome.

    Raises:
        RuntimeError: Workers need an API key that is not set.
    """
    from agent_forge.orchestration.super_agent_runtime import build_super_dispatcher

    overrides: dict[str, Any] = {}
    if request.provider:
        overrides["agent.default_provider"] = request.provider
    if request.model:
        overrides["agent.default_model"] = request.model
    cfg = load_config(cli_overrides=overrides or None)
    ledger, _dir = await asyncio.to_thread(load_super_ledger, request.root, config=cfg)
    verify = (request.verify_command or "").strip() or None
    dispatcher, _bus = build_super_dispatcher(
        request.root,
        ledger,
        cfg,
        provider_override=request.provider,
        verify_command=verify,
        auto_integrate=False,
    )
    batch = await dispatcher.run_until_idle()
    return {
        "ready_for_review": list(batch.ready_for_review_ids),
        "integrated": list(batch.integrated_ids),
        "blocked": list(batch.blocked_ids),
        "failed": list(batch.failed_ids),
    }


@dataclass
class _DispatchRecord:
    request: DispatchRequest
    started_at: float
    finished_at: float | None = None
    error: str = ""
    result: DispatchResult | None = None


class SuperDispatchRunner:
    """Owns at most one background dispatch at a time for the Studio server."""

    def __init__(self, dispatch_fn: DispatchFn | None = None) -> None:
        self._dispatch_fn: DispatchFn = dispatch_fn or run_admitted_tickets
        self._task: asyncio.Task[None] | None = None
        self._record: _DispatchRecord | None = None

    @property
    def running(self) -> bool:
        """Whether a dispatch is in progress."""
        return self._task is not None and not self._task.done()

    def running_for(self, root: Path) -> bool:
        """Whether a dispatch is in progress for workspace *root*."""
        return self.running and self._record is not None and self._record.request.root == root

    def start(
        self,
        root: Path,
        *,
        provider: str | None = None,
        model: str | None = None,
        verify_command: str | None = None,
    ) -> None:
        """Start dispatching ready tickets for *root* in the background.

        Raises:
            RuntimeError: A dispatch is already running.
        """
        if self.running:
            msg = "Workers are already running. Wait for them to finish."
            raise RuntimeError(msg)
        request = DispatchRequest(
            root=root, provider=provider, model=model, verify_command=verify_command
        )
        record = _DispatchRecord(request=request, started_at=time.time())
        self._record = record
        self._task = asyncio.create_task(self._run(record))

    async def _run(self, record: _DispatchRecord) -> None:
        try:
            record.result = await self._dispatch_fn(record.request)
        except asyncio.CancelledError:
            record.error = "Dispatch was cancelled."
            raise
        except Exception as exc:  # noqa: BLE001 — any worker failure is reported to Studio
            _logger.warning("Super-Agent dispatch failed: %s", exc)
            record.error = str(exc) or exc.__class__.__name__
        finally:
            record.finished_at = time.time()

    async def aclose(self) -> None:
        """Cancel a running dispatch, for server shutdown."""
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def snapshot(self, root: Path) -> dict[str, Any]:
        """Serialize the latest dispatch for workspace *root* as a JSON-safe dict."""
        record = self._record
        if record is None or record.request.root != root:
            return {"running": False}
        return {
            "running": self.running,
            "provider": record.request.provider or "",
            "model": record.request.model or "",
            "verify_command": record.request.verify_command or "",
            "started_at": record.started_at,
            "finished_at": record.finished_at,
            "error": record.error,
            "result": record.result,
        }


__all__ = [
    "DispatchFn",
    "DispatchRequest",
    "DispatchResult",
    "SuperDispatchRunner",
    "run_admitted_tickets",
]
