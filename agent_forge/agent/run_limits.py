"""Show the model its run limits and its usage against them (issue #503).

A model plans better when it can see its real limits. The loop enforces a step
limit, a token budget, and optional cost and time limits; this module renders
them as short notes the model reads:

- a limits note appended to the user message that starts a run, and
- a status line after the last tool result of each step, sent as a harness
  note beside the result, never inside it. Interactive sessions skip it.

Both notes start with a fixed marker so replays can strip them from what the
user sees. The hard limits stay enforced by :mod:`agent_forge.agent.budget`.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_forge.agent.models import AgentConfig

LIMITS_MARKER = "[Run limits]"
STATUS_MARKER = "[Run status]"
_NOTE_SUFFIX = re.compile(r"\n\n\[Run (?:limits|status)\] [^\n]*\Z")


def _duration(seconds: float) -> str:
    total = max(0, round(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def limits_note(config: AgentConfig) -> str:
    """Return the note that tells the model this run's limits.

    Args:
        config: The run's configuration.

    Returns:
        One line, starting with :data:`LIMITS_MARKER`.
    """
    parts = [f"{config.max_iterations} steps (one step is one model reply)"]
    if config.max_tokens_per_run > 0:
        parts.append(
            f"{config.max_tokens_per_run:,} tokens across all model calls "
            "(cached input counts a tenth)"
        )
    if config.max_cost_usd is not None:
        parts.append(f"${config.max_cost_usd:.2f}")
    if config.max_duration_seconds is not None:
        parts.append(_duration(config.max_duration_seconds))
    usage = (
        "A usage line from the harness follows each step's tool results. "
        if config.usage_notes
        else ""
    )
    return (
        f"{LIMITS_MARKER} This task may use up to {', '.join(parts)}. {usage}"
        "Use what the task needs; the run stops when a limit is reached, so finish "
        "the work and its checks within them."
    )


def status_line(
    config: AgentConfig,
    *,
    step: int,
    tokens: int,
    cost_usd: float,
    elapsed_seconds: float,
) -> str:
    """Return the per-step usage line for the model.

    Args:
        config: The run's configuration, for the limits.
        step: Steps used so far.
        tokens: Tokens used of the budget so far (``TokenUsage.budget_tokens``).
        cost_usd: Cost so far in US dollars.
        elapsed_seconds: Time since the run started.

    Returns:
        One line, starting with :data:`STATUS_MARKER`.
    """
    parts = [f"step {step} of {config.max_iterations}"]
    if config.max_tokens_per_run > 0:
        parts.append(f"{tokens:,} of {config.max_tokens_per_run:,} tokens")
    if config.max_cost_usd is not None:
        parts.append(f"${cost_usd:.2f} of ${config.max_cost_usd:.2f}")
    elapsed = _duration(elapsed_seconds)
    if config.max_duration_seconds is not None:
        parts.append(f"{elapsed} of {_duration(config.max_duration_seconds)}")
    else:
        parts.append(f"{elapsed} elapsed")
    return f"{STATUS_MARKER} " + " · ".join(parts)


def append_note(content: str, note: str) -> str:
    """Append *note* to *content*, replacing a run note already at its end."""
    return strip_note(content) + "\n\n" + note


def strip_note(content: str) -> str:
    """Remove a trailing run limits or status note, for text shown to the user."""
    return _NOTE_SUFFIX.sub("", content)
