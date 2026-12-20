"""Agent Forge exception hierarchy.

Follows the error taxonomy in docs/archive/spec/reliability-testing-and-deployment.md § 7.1.
All exceptions inherit from :class:`AgentForgeError`.
"""

from __future__ import annotations

import re
from typing import Any


class AgentForgeError(Exception):
    """Base exception for all Agent Forge errors."""


# ---------------------------------------------------------------------------
# LLM Errors
# ---------------------------------------------------------------------------


class LLMError(AgentForgeError):
    """Errors from LLM provider interactions."""


class LLMRateLimitError(LLMError):
    """Rate limit exceeded — should trigger retry with backoff."""


class LLMAuthError(LLMError):
    """Invalid API key or unauthorized — fail immediately."""


class LLMContextOverflowError(LLMError):
    """Prompt exceeds model context window."""


class LLMTimeoutError(LLMError):
    """LLM request timed out."""


class LLMResponseError(LLMError):
    """Malformed or unparseable response from the LLM."""


class LLMRefusalError(LLMError):
    """The model declined the request (Anthropic ``stop_reason: "refusal"``).

    Retrying the same request gets the same answer, so the run stops and says why.
    """


class LLMConnectionError(LLMError):
    """The provider could not be reached: refused, reset, DNS failure or a dropped stream."""


# ---------------------------------------------------------------------------
# Tool Errors
# ---------------------------------------------------------------------------


class ToolError(AgentForgeError):
    """Errors from tool execution."""


class ToolNotFoundError(ToolError):
    """LLM requested a tool that doesn't exist."""


class ToolTimeoutError(ToolError):
    """Tool execution exceeded timeout."""


class ToolExecutionError(ToolError):
    """Tool returned non-zero exit code or sandbox transient failure."""


# ---------------------------------------------------------------------------
# Sandbox Errors
# ---------------------------------------------------------------------------


class SandboxError(AgentForgeError):
    """Errors from sandbox operations."""


class SandboxStartupError(SandboxError):
    """Failed to create or start the sandbox container."""


class SandboxTimeoutError(SandboxError):
    """Sandbox container lifetime exceeded."""


# ---------------------------------------------------------------------------
# State Machine Errors
# ---------------------------------------------------------------------------


class InvalidStateTransitionError(AgentForgeError):
    """Invalid run state transition attempted."""


def provider_error_detail(resp: Any, *, limit: int = 200) -> str:
    """Return the first line of a provider's own error message, or ``""``.

    Args:
        resp: An ``httpx.Response`` whose body has been read.
        limit: Longest detail returned; longer text is cut with ``...``.

    Returns:
        ``error.message`` from a JSON body, else the start of the body text.
    """
    detail = ""
    try:
        body = resp.json()
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            detail = str(error.get("message") or "")
        elif isinstance(error, str):
            detail = error
    except Exception:  # noqa: BLE001 — a non-JSON body falls back to text
        detail = ""
    if not detail:
        try:
            detail = resp.text.strip()
        except Exception:  # noqa: BLE001 — streamed body may be unread
            detail = ""
    detail = detail.strip().splitlines()[0].strip() if detail.strip() else ""
    # Some providers echo the request URL, which can hold a key: never repeat one.
    detail = re.sub(r"(?i)(key=)[^&\s]+", r"\1***", detail)
    if len(detail) > limit:
        detail = detail[: limit - 3].rstrip() + "..."
    return detail


def forbidden_message(provider: str, resp: Any, env_var: str) -> str:
    """Describe an HTTP 403 without calling the key invalid.

    A 403 often comes from a network policy, a region rule or a key that lacks a
    permission; the key itself may be right. The provider's own words say which.

    Args:
        provider: Display name, for example ``"Anthropic"``.
        resp: The ``httpx.Response``; its body must already be read.
        env_var: Environment variable that holds the key, for the hint.

    Returns:
        A message that names HTTP 403, the provider's explanation and a next step.
    """
    detail = provider_error_detail(resp)
    message = f"{provider} refused the request (HTTP 403)"
    if detail:
        message += f": {detail.rstrip('.')}"
    return (
        f"{message}. The key may still be valid: a network policy, region or key "
        f"permission can cause this. Check {env_var} and where the request comes from."
    )


def retries_exhausted_message(provider: str, resp: Any, max_retries: int) -> str:
    """Describe a retryable HTTP failure that outlived its retries.

    Args:
        provider: Display name, for example ``"Gemini"``.
        resp: The last ``httpx.Response``; its body must already be read.
        max_retries: Retries attempted.

    Returns:
        A message with the status, the provider's own explanation, and a next step.
    """
    status = resp.status_code
    detail = provider_error_detail(resp)
    if is_quota_exhausted(resp):
        what = "quota exhausted"
    elif status == 429:
        what = f"rate limit exceeded after {max_retries} retries"
    else:
        what = f"API returned HTTP {status} after {max_retries} retries"
    message = f"{provider} {what}"
    if detail:
        message += f": {detail.rstrip('.')}"
    return f"{message}. Try again later, or choose another model with --model."


_QUOTA_MARKERS = (
    "insufficient_quota",
    "exceeded your current quota",
    "per day",
    "perday",
    "credit_balance_exhausted",
    "no credits remaining",
    "credit balance is too low",
)


def is_quota_exhausted(resp: Any) -> bool:
    """Return whether an HTTP 429 means a spent quota rather than a burst limit.

    A daily or billing quota does not recover within the retry window, so
    callers fail fast instead of backing off for minutes.

    Args:
        resp: An ``httpx.Response`` whose body has been read.

    Returns:
        ``True`` when the body names an exhausted daily or billing quota.
    """
    if resp.status_code != 429:
        return False
    try:
        text = resp.text.lower()
    except Exception:  # noqa: BLE001 — streamed body may be unread
        return False
    return any(marker in text for marker in _QUOTA_MARKERS)


def connection_error_message(provider: str, base_url: str, exc: BaseException) -> str:
    """Describe a transport failure without leaking request details.

    Args:
        provider: Provider display name, such as ``"Anthropic"``.
        base_url: The endpoint the adapter called.
        exc: The ``httpx`` transport error.

    Returns:
        One sentence naming the endpoint and the low-level reason.
    """
    reason = str(exc).strip() or type(exc).__name__
    # Some providers (Gemini) pass the key as a query parameter: never echo one.
    reason = re.sub(r"(?i)(key=)[^&\s]+", r"\1***", reason)
    return f"Could not reach {provider} at {base_url}: {reason}"
