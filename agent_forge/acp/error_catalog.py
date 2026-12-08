"""Turn run-ending errors into messages an editor user can act on (#328).

Provider, bridge and sandbox errors carry text written for the command line.
The catalog maps each known failure to a title, a cause and recovery actions
that an ACP client such as Studio can offer as buttons, and drops CLI-only
advice such as ``--model`` from the text it shows.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

#: Recovery actions a client may offer. Clients ignore ids they do not know.
ACTION_LABELS: dict[str, str] = {
    "retry": "Try again",
    "switch_model": "Choose another model",
    "switch_provider": "Choose another provider",
    "new_session": "Start a new conversation",
    "add_key": "Add an API key",
    "continue": "Continue with more budget",
}

_CLI_FLAG = re.compile(r"(?<![\w-])--[a-z][\w-]*")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_MAX_DETAIL_CHARS = 600


@dataclass(frozen=True)
class ErrorInfo:
    """A run-ending error as a client should show it."""

    code: str
    title: str
    cause: str
    actions: list[str]
    detail: str
    run_id: str | None = None
    journal: dict[str, Any] | None = None
    action_labels: dict[str, str] = field(default_factory=dict)

    def to_meta(self) -> dict[str, Any]:
        """Return the JSON form sent in ``_meta.agentForge.error``."""
        data = asdict(self)
        return {
            "code": data["code"],
            "title": data["title"],
            "cause": data["cause"],
            "actions": [{"id": a, "label": ACTION_LABELS.get(a, a)} for a in self.actions],
            "detail": data["detail"],
            **({"runId": self.run_id} if self.run_id else {}),
            **({"journal": self.journal} if self.journal else {}),
        }

    def as_text(self) -> str:
        """One plain-text line for clients that show only text."""
        return f"{self.title}. {self.cause}".strip()


def strip_cli_advice(message: str) -> str:
    """Drop sentences that tell the user to pass a command-line flag."""
    sentences = _SENTENCE_END.split(message.strip())
    kept = [s for s in sentences if not _CLI_FLAG.search(s)]
    text = " ".join(kept).strip()
    if len(text) > _MAX_DETAIL_CHARS:
        text = text[: _MAX_DETAIL_CHARS - 1].rstrip() + "…"
    return text


def _has(text: str, *needles: str) -> bool:
    return any(n in text for n in needles)


def _env_var_hint(message: str) -> str:
    match = re.search(r"\b([A-Z][A-Z0-9_]*(?:API_KEY|_KEY|_TOKEN))\b", message)
    return match.group(1) if match else "the provider's API key variable"


def describe_error(
    message: str,
    *,
    error_type: str = "",
    run_id: str | None = None,
    journal: dict[str, Any] | None = None,
) -> ErrorInfo:
    """Classify a run-ending error.

    Args:
        message: The error text, as raised or as stored in ``run.error``.
        error_type: The exception class name, when known.
        run_id: The run that failed, for a link to its journal.
        journal: ``{"path": ..., "seq": ...}`` of the journal entry that recorded it.

    Returns:
        The error with a title, a cause, recovery action ids and CLI-free detail.
    """
    lower = message.lower()
    detail = strip_cli_advice(message)
    code, title, cause, actions = _classify(lower, error_type, message)
    return ErrorInfo(
        code=code,
        title=title,
        cause=cause,
        actions=actions,
        detail=detail,
        run_id=run_id,
        journal=journal,
    )


def _budget_kind(lower: str) -> str:
    if lower.startswith("cost"):
        return "cost"
    if lower.startswith("time"):
        return "time"
    return "token"


def _classify_sandbox(lower: str, error_type: str) -> tuple[str, str, str, list[str]] | None:
    if _has(lower, "sandbox image") and _has(lower, "not available", "no such image", "not found"):
        return (
            "sandbox_image",
            "The sandbox image is missing",
            "Docker is running but the agent's sandbox image is not built. Build it with "
            "`make build-sandbox` in the agent-forge checkout, or set AGENT_FORGE_SANDBOX_IMAGE "
            "to an image you have, then try again.",
            ["retry"],
        )
    if _has(
        lower,
        "server api version",
        "docker daemon",
        "cannot connect to the docker",
        "docker.sock",
    ) or (error_type in ("ConnectionError", "DockerException") and "docker" in lower):
        return (
            "docker_down",
            "Docker is not running",
            "The agent runs commands in a Docker sandbox, and Studio cannot reach Docker. "
            "Start Docker Desktop or the Docker service, then try again.",
            ["retry"],
        )
    if error_type in ("SandboxStartupError", "SandboxTimeoutError") or _has(
        lower,
        "sandbox",
        "docker daemon",
        "bubblewrap",
        "bwrap",
        # docker-py when the daemon is down: "Error while fetching server API version"
        "server api version",
    ):
        return (
            "sandbox_start",
            "The agent's sandbox could not start",
            "Check that Docker is running and the sandbox image exists, then try again.",
            ["retry"],
        )
    return None


def _classify(lower: str, error_type: str, message: str) -> tuple[str, str, str, list[str]]:
    if _has(lower, "budget exceeded", "max iterations reached"):
        what = "step" if "iterations" in lower else _budget_kind(lower)
        return (
            "budget",
            f"Stopped at agent-forge's {what} limit for one run",
            "This is agent-forge's own per-run limit, not your provider account. The work "
            "so far is kept: continue to pick up where it stopped, with a fresh budget.",
            ["continue", "retry"],
        )
    if _has(lower, "quota exhausted", "insufficient_quota", "exceeded your current quota"):
        return (
            "quota_exhausted",
            "The model's quota is used up",
            "The provider refused the request until the quota resets. Choose another model "
            "or provider, or try again later.",
            ["switch_model", "switch_provider", "retry"],
        )
    if error_type == "LLMRateLimitError" or _has(lower, "rate limit", "http 429"):
        return (
            "rate_limited",
            "The provider is rate limiting requests",
            "Too many requests in a short time. Wait a moment and try again, or choose "
            "another model.",
            ["retry", "switch_model"],
        )
    if _has(lower, "missing api key", "no api key for provider"):
        env = _env_var_hint(message)
        return (
            "missing_key",
            "No API key is set for this provider",
            f"Add a key in Studio, or set {env} where Studio starts and restart it. "
            "Or choose a provider whose key is set.",
            ["add_key", "switch_provider"],
        )
    if error_type == "LLMAuthError" or _has(
        lower, "authentication failed", "invalid api key", "invalid x-api-key", "http 401"
    ):
        env = _env_var_hint(message)
        return (
            "invalid_key",
            "The provider rejected the API key",
            f"Check {env}: it is missing, mistyped or revoked. Replace the key in Studio, "
            "or choose another provider.",
            ["add_key", "switch_provider", "retry"],
        )
    if error_type == "LLMContextOverflowError" or _has(
        lower, "context length", "context window", "prompt is too long", "maximum context"
    ):
        return (
            "context_overflow",
            "The conversation no longer fits the model's context",
            "Start a new conversation, or choose a model with a larger context window.",
            ["new_session", "switch_model"],
        )
    sandbox = _classify_sandbox(lower, error_type)
    if sandbox is not None:
        return sandbox
    if error_type in ("LLMTimeoutError", "LLMConnectionError") or _has(
        lower,
        "could not reach",
        "all connection attempts failed",
        "timed out",
        "timeout",
        "connecterror",
        "connection refused",
        "connection reset",
        "name or service not known",
        "network is unreachable",
        "temporary failure in name resolution",
    ):
        return (
            "network",
            "The provider could not be reached",
            "Check the network connection and any proxy, then try again.",
            ["retry"],
        )
    return (
        "unknown",
        "The turn failed",
        "The agent stopped with an error it could not recover from.",
        ["retry"],
    )
