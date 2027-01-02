"""Account for agent runs that start inside another run's tool call.

An app can let one agent call another (``Agent.as_tool``), or start an
``Agent`` from its own function tool. Either way the inner run belongs to the
outer one: its tokens and cost count for the caller and against the caller's
limits, and text it read from outside the project marks the caller too.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_forge.outside_text import outside_text_was_read

if TYPE_CHECKING:
    from collections.abc import Iterator

    from agent_forge.agent.models import AgentConfig, AgentRun

MAX_DEPTH = 5
"""How many agents deep a chain of calls may go, so agents cannot call each other forever."""


@dataclass(frozen=True)
class CallingRun:
    """The tool call that code is running in."""

    run: AgentRun
    tool: str
    depth: int = 1


_calling: ContextVar[CallingRun | None] = ContextVar("agent_forge_calling_run", default=None)
# A sync function tool runs in a thread, so two inner runs can end at once.
_lock = threading.Lock()


class DelegationLimitError(ValueError):
    """The calling run's limits leave nothing for another agent."""


def calling_run() -> CallingRun | None:
    """The tool call this code runs in, or ``None`` outside any run."""
    return _calling.get()


@contextmanager
def calling(run: AgentRun, tool: str) -> Iterator[None]:
    """Attribute the runs started here to *run*'s call of *tool*."""
    outer = _calling.get()
    token = _calling.set(CallingRun(run, tool, outer.depth + 1 if outer else 1))
    try:
        yield
    finally:
        _calling.reset(token)


def limit_to_caller(config: AgentConfig, caller: CallingRun) -> None:
    """Lower *config*'s limits to what the calling run has left.

    Runs that work at the same time each get what was left when they started.

    Raises:
        DelegationLimitError: Nothing is left, or the chain of calls is too deep.
    """
    if caller.depth > MAX_DEPTH:
        msg = f"Agents may call each other at most {MAX_DEPTH} deep."
        raise DelegationLimitError(msg)
    outer = caller.run
    tokens = outer.config.max_tokens_per_run - outer.total_tokens.budget_tokens
    if tokens <= 0:
        msg = "The calling agent has no tokens left for another agent."
        raise DelegationLimitError(msg)
    config.max_tokens_per_run = min(config.max_tokens_per_run, tokens)
    cap = outer.config.max_cost_usd
    if cap is None or cap <= 0:
        return
    left = cap - outer.cost_usd
    if left <= 0:
        msg = f"The calling agent has used its cost limit of ${cap:.2f}."
        raise DelegationLimitError(msg)
    own = config.max_cost_usd
    config.max_cost_usd = min(own, left) if own is not None and own > 0 else left


def inherit_outside_text(run: AgentRun) -> None:
    """Mark *run* when the call that started it came after outside text."""
    if outside_text_was_read():
        run.outside_text = True


def add_cost_to_caller(run: AgentRun) -> None:
    """Count what a subagent's *run* cost; the caller adds its tokens itself."""
    caller = calling_run()
    if caller is None:
        return
    with _lock:
        caller.run.delegated_tokens = caller.run.delegated_tokens + run.total_tokens
        caller.run.delegated_cost_usd += run.cost_usd


def add_to_caller(caller: CallingRun, run: AgentRun, result: Any) -> None:
    """Count the finished *run* as part of the calling run."""
    outer = caller.run
    with _lock:
        outer.total_tokens = outer.total_tokens + run.total_tokens
        outer.delegated_tokens = outer.delegated_tokens + run.total_tokens
        outer.delegated_cost_usd += run.cost_usd
        outer.delegated.append((caller.tool, result))
        if run.outside_text:
            outer.outside_text = True
