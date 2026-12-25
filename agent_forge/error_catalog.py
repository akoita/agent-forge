"""Turn run-ending errors into messages a user can act on (#328).

The catalog maps each known failure to a title, a cause and recovery actions.
Its text names no interface: Studio offers the actions as buttons, and terminal
chat prints the original message below, with its command-line advice.
:func:`strip_cli_advice` drops advice such as ``--model`` where it cannot be used.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from agent_forge.sandbox.image_build import bundled_dockerfile

#: Recovery actions a client may offer. Clients ignore ids they do not know.
ACTION_LABELS: dict[str, str] = {
    "retry": "Try again",
    "switch_model": "Choose another model",
    "switch_provider": "Choose another provider",
    "new_session": "Start a new conversation",
    "add_key": "Add an API key",
    "continue": "Continue with more budget",
    "build_image": "Build the sandbox image",
}

_CLI_FLAG = re.compile(r"(?<![\w-])--[a-z][\w-]*")
#: A command quoted after a colon is what ran, as in "Check failed: `make --quiet`".
_WHAT_RAN = re.compile(r": `[^`]*`")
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
    image: str | None = None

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
            **({"image": self.image} if self.image else {}),
        }

    def as_terminal_text(self, message: str) -> str:
        """Lines for a terminal: the title and cause, then the original *message*."""
        message = message.strip()
        if self.code == "unknown":
            return message or self.title
        lines = [self.title, self.cause]
        if message and message not in self.cause:
            lines.append(f"Details: {message}")
        return "\n".join(lines)

    def as_text(self) -> str:
        """One plain-text line for clients that show only text."""
        return f"{self.title}. {self.cause}".strip()


def strip_cli_advice(message: str) -> str:
    """Drop sentences that tell the user to pass a command-line flag.

    A sentence that quotes the command that ran, with its flags, is no advice.
    A message with nothing else is kept whole: an empty reason helps nobody.
    """
    sentences = _SENTENCE_END.split(message.strip())
    kept = [s for s in sentences if not _CLI_FLAG.search(_WHAT_RAN.sub("", s))]
    text = " ".join(kept).strip() or " ".join(message.split())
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
    image = _missing_image(message) if code == "sandbox_image" else None
    if image and bundled_dockerfile(image) is not None:
        actions = ["build_image", *actions]
    return ErrorInfo(
        code=code,
        title=title,
        cause=cause,
        actions=actions,
        detail=detail,
        run_id=run_id,
        journal=journal,
        image=image,
    )


def _budget_kind(lower: str) -> str:
    if lower.startswith("cost"):
        return "cost"
    if lower.startswith("time"):
        return "time"
    return "token"


_IMAGE_PATTERNS = (
    re.compile(r"sandbox image '([^']+)'", re.IGNORECASE),
    re.compile(r"no such image: ([\w./:@-]+)", re.IGNORECASE),
    re.compile(r"pull access denied for ([\w./:@-]+)", re.IGNORECASE),
)
_MISSING_IMAGE = ("no such image", "pull access denied", "not available locally")
_MOUNT_FAILURE = (
    "mounts denied",
    "invalid mount config",
    "bind source path does not exist",
    "error while creating mount source path",
    "not a directory: unknown",
)


def _missing_image(message: str) -> str | None:
    """The image name a missing-image error names, if any."""
    for pattern in _IMAGE_PATTERNS:
        match = pattern.search(message)
        if match:
            name = match.group(1).rstrip(".,;:")
            if ":" not in name.rsplit("/", 1)[-1] and "@" not in name:
                name += ":latest"
            return name
    return None


def _docker_reason(message: str) -> str:
    """The last, most specific clause of a sandbox error, for the card's cause."""
    text = message.strip()
    for marker in ("Docker said:", "attempts:", "failed:"):
        if marker in text:
            text = text.rsplit(marker, 1)[1].strip()
            break
    text = strip_cli_advice(text) or text
    text = " ".join(text.split())
    if len(text) > 240:
        text = text[:239].rstrip() + "…"
    if text and text[-1] not in ".!?…":
        text += "."
    return text


def _classify_sandbox(
    lower: str, error_type: str, message: str
) -> tuple[str, str, str, list[str]] | None:
    if _has(lower, "sandbox image") and _has(lower, "is out of date"):
        image = _missing_image(message)
        name = f"`{image}`" if image else "The sandbox image"
        return (
            "sandbox_image",
            "The sandbox image is out of date",
            f"{name} was built from an older Dockerfile than this version of Agent Forge "
            "ships, so its toolchains may be behind. Build it again to replace it.",
            ["retry"],
        )
    if _has(lower, *_MISSING_IMAGE) or (
        _has(lower, "sandbox image") and _has(lower, "not available", "not found")
    ):
        image = _missing_image(message)
        name = f"`{image}`" if image else "the agent's sandbox image"
        if image and bundled_dockerfile(image) is not None:
            fix = "Build it, which takes a few minutes the first time."
        else:
            fix = "Build or pull it, or set the sandbox image in agent-forge.toml to one you have."
        return (
            "sandbox_image",
            "The sandbox image is missing",
            f"This project needs {name}, and Docker does not have it. {fix}",
            ["retry"],
        )
    if _has(lower, "permission denied") and _has(lower, "docker.sock", "docker daemon socket"):
        return (
            "docker_permission",
            "Agent Forge is not allowed to use Docker",
            "Docker is running, but your user cannot open its socket. "
            "Add the user to the docker group (`sudo usermod -aG docker $USER`), open a new "
            "terminal, restart Agent Forge, then try again.",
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
            "The agent runs commands in a Docker sandbox, and Agent Forge cannot reach Docker. "
            "Start Docker Desktop or the Docker service, then try again.",
            ["retry"],
        )
    if _has(lower, *_MOUNT_FAILURE):
        return (
            "sandbox_mount",
            "Docker cannot mount the project folder",
            f"Docker refused to mount the project into the sandbox: {_docker_reason(message)} "
            "Check that Docker can see this folder (with Docker Desktop, enable file sharing "
            "or WSL integration for it), then try again.",
            ["retry"],
        )
    if _has(lower, "egress proxy", "egress network"):
        return (
            "sandbox_network",
            "The sandbox network could not start",
            f"{_docker_reason(message)} Turn network access off for this session, or try again.",
            ["retry"],
        )
    if _has(lower, "setup_command failed"):
        return (
            "sandbox_setup",
            "The sandbox setup command failed",
            f"The project's sandbox setup command did not finish: {_docker_reason(message)}",
            ["retry"],
        )
    if error_type in ("SandboxStartupError", "SandboxTimeoutError") or _has(
        lower,
        "sandbox",
        "bubblewrap",
        "bwrap",
    ):
        reason = _docker_reason(message)
        return (
            "sandbox_start",
            "The agent's sandbox could not start",
            reason or "The sandbox did not start.",
            ["retry"],
        )
    return None


#: Provider replies that mean the account has no credit left, not a short-lived limit.
_BILLING_MARKERS = (
    "credit balance is too low",
    "credit_balance_exhausted",
    "no credits remaining",
)


def _classify_account(lower: str) -> tuple[str, str, str, list[str]] | None:
    """Name a provider account that refuses work: no credit, no quota, or HTTP 403."""
    if _has(lower, *_BILLING_MARKERS):
        return (
            "out_of_credit",
            "The provider account is out of credit",
            "The provider refuses every request until the account has credit again. Add "
            "credit in the provider's billing settings, or choose a model from another "
            "provider.",
            ["switch_provider", "switch_model", "retry"],
        )
    if _has(lower, "quota exhausted", "insufficient_quota", "exceeded your current quota"):
        return (
            "quota_exhausted",
            "The model's quota is used up",
            "The provider refused the request until the quota resets. Choose another model "
            "or provider, or try again later.",
            ["switch_model", "switch_provider", "retry"],
        )
    if _has(lower, "refused the request (http 403)"):
        return (
            "request_refused",
            "The provider refused the request",
            "It answered 403 Forbidden. The key may still be valid: a network policy, "
            "region rule or missing key permission also causes this. The provider's "
            "message below says which.",
            ["switch_provider", "add_key", "retry"],
        )
    return None


def _classify_stop(lower: str) -> tuple[str, str, str, list[str]] | None:
    """A run that agent-forge itself ended."""
    if _has(lower, "budget exceeded", "max iterations reached"):
        what = "step" if "iterations" in lower else _budget_kind(lower)
        return (
            "budget",
            f"Stopped at agent-forge's {what} limit for one run",
            "This is agent-forge's own per-run limit, not your provider account. The work "
            "so far is kept: continue to pick up where it stopped, with a fresh budget.",
            ["continue", "retry"],
        )
    own = ("stopped after", "a subagent stopped. stopped after")
    if lower.startswith(own) and "refused action" in lower:
        return (
            "refused_actions",
            "Stopped after refused actions",
            "The agent kept asking for actions that were refused. Send a message to go on.",
            [],
        )
    return None


def _classify(lower: str, error_type: str, message: str) -> tuple[str, str, str, list[str]]:
    stopped = _classify_stop(lower)
    if stopped is not None:
        return stopped
    if error_type == "LLMRefusalError" or _has(lower, "declined this request"):
        return (
            "refused",
            "The model declined this request",
            "Its safety checks stopped the reply. This is often a false alarm on "
            "security-related code: rephrase the request, or choose another model and "
            "try again.",
            ["switch_model", "retry"],
        )
    account = _classify_account(lower)
    if account is not None:
        return account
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
            f"Add a key, or set {env} and restart Agent Forge. "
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
            f"Check {env}: it is missing, mistyped or revoked. Replace the key, "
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
    sandbox = _classify_sandbox(lower, error_type, message)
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
