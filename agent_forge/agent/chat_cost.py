"""Spend readouts for interactive chat sessions (``/cost`` and the per-turn line)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent_forge.agent.session import DevSession

_SHOWN_TURNS = 10
_PROMPT_CHARS = 48


def format_usd(amount: float) -> str:
    """Format a USD estimate with enough precision for sub-cent model calls."""
    if amount >= 1:
        return f"${amount:,.2f}"
    return f"${amount:.4f}"


def cost_report(
    session: DevSession, *, cap_usd: float | None, left_usd: float | None
) -> tuple[str, dict[str, Any]]:
    """Describe what *session* spent, per turn and in total.

    Args:
        session: The chat session.
        cap_usd: The session spend cap, or ``None``.
        left_usd: What the cap has left, or ``None``.

    Returns:
        The text for the terminal and a JSON-ready payload.
    """
    total = session.total_cost_usd
    lines = [f"Session cost: {format_usd(total)} over {len(session.turns)} turn(s)"]
    for turn in session.turns[-_SHOWN_TURNS:]:
        prompt = " ".join(turn.prompt.split())
        if len(prompt) > _PROMPT_CHARS:
            prompt = prompt[: _PROMPT_CHARS - 1] + "…"
        lines.append(
            f"  #{turn.turn_index + 1} {format_usd(turn.cost_usd)} "
            f"({turn.tokens.total_tokens:,} tokens) {prompt}"
        )
    hidden = len(session.turns) - _SHOWN_TURNS
    if hidden > 0:
        lines.append(f"  … {hidden} earlier turn(s) not shown")
    if cap_usd is not None:
        lines.append(f"Spend cap: {format_usd(cap_usd)} ({format_usd(left_usd or 0.0)} left)")
    lines.append("Costs are estimates from token counts and the model price table.")
    payload = {
        "total_cost_usd": round(total, 6),
        "max_session_cost_usd": cap_usd,
        "turns": [
            {"turn": turn.turn_index + 1, "cost_usd": round(turn.cost_usd, 6)}
            for turn in session.turns
        ],
    }
    return "\n".join(lines), payload
