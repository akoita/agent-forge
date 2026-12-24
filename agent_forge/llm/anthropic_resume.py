"""Resumable Messages (beta): continue a Claude reply that stopped before its end.

A reply that reaches ``max_tokens`` or the server timeout can come with a
resumption token. Sending the same request again, with the reply's complete
blocks and that token, makes Claude go on from where it stopped, even inside
a sentence or a tool call.

Each resuming request is billed and reads the earlier output as input, so the
adapter resumes only when the caller agrees (:attr:`LLMConfig.allow_resume`).
See https://platform.claude.com/docs/en/build-with-claude/resumption.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent_forge.llm.base import LLMConfig

RESUMPTION_BETA = "resumption-2026-10-08"
#: Stops that leave a reply unfinished; the last tool call may be incomplete.
CUT_OFF_REASONS = frozenset({"max_tokens", "server_timeout"})
#: Models that can continue an incomplete block: Opus 4.8 and the Claude 5 families.
_RESUMABLE_RE = re.compile(r"^claude-(?:fable|mythos|opus-5|opus-4-8|sonnet-5|haiku-5)(?:[.\-_]|$)")


def enable_resumption(body: dict[str, Any], config: LLMConfig) -> None:
    """Ask for a resumption token, where the caller and the model allow one.

    A request with an output format never gets a token inside a text block, so
    it is left alone.
    """
    if config.allow_resume is None or config.response_schema:
        return
    if _RESUMABLE_RE.match(config.model.strip().lower()):
        body["resumption"] = {"type": "enabled"}


def resumption_token(stop_details: dict[str, Any] | None) -> str | None:
    """Return the token of a paused reply, or None when it cannot be resumed."""
    resumption = (stop_details or {}).get("resumption")
    if not isinstance(resumption, dict) or resumption.get("type") != "available":
        return None
    return resumption.get("token") or None


def resuming_body(body: dict[str, Any], blocks: list[dict[str, Any]], token: str) -> dict[str, Any]:
    """Return the request that continues a paused turn.

    The API refuses a resuming request that differs from the first one in
    anything but the token and the appended blocks.

    Args:
        body: The first request of the turn.
        blocks: Every complete block of the turn so far.
        token: The token of the latest response.
    """
    messages = list(body["messages"])
    if blocks:
        messages.append({"role": "assistant", "content": blocks})
    return {**body, "messages": messages, "resumption": {"type": "enabled", "token": token}}
