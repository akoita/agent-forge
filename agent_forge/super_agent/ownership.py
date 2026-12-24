"""Take a folder's threads for this program while it acts on them (RFC-013)."""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING, Any, Concatenate, ParamSpec, TypeVar

from agent_forge.orchestration.folder_lock import (
    FolderBusyError,
    FolderHold,
    held_elsewhere,
    hold_folder,
)
from agent_forge.orchestration.super_agent_store import resolve_ledger_dir
from agent_forge.super_agent.super_thread_state import ThreadError

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine
    from pathlib import Path

P = ParamSpec("P")
T = TypeVar("T")

RUNS_ELSEWHERE_DETAIL = "Runs in another Agent Forge program."


def runs_elsewhere(root: Path) -> bool:
    """Whether another program runs the threads of *root* now."""
    return held_elsewhere(resolve_ledger_dir(root))


def hold_threads(root: Path) -> FolderHold:
    """Hold the threads of *root* until the result is released.

    Raises:
        ThreadError: Another program holds them.
    """
    try:
        return hold_folder(resolve_ledger_dir(root))
    except FolderBusyError as exc:
        raise ThreadError(str(exc)) from exc


def acts_on_threads(
    method: Callable[Concatenate[Any, Path, P], Coroutine[Any, Any, T]],
) -> Callable[Concatenate[Any, Path, P], Coroutine[Any, Any, T]]:
    """Hold the folder while *method*, whose first argument is the folder, runs."""

    @functools.wraps(method)
    async def _held(self: Any, root: Path, /, *args: P.args, **kwargs: P.kwargs) -> T:
        hold = hold_threads(root)
        try:
            return await method(self, root, *args, **kwargs)
        finally:
            hold.release()

    return _held


def spawn_holding(root: Path, work: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
    """Run *work* in the background, holding the folder until it ends."""
    try:
        hold = hold_threads(root)
    except ThreadError:
        work.close()
        raise
    task = asyncio.create_task(work)
    task.add_done_callback(lambda _done: hold.release())
    return task
