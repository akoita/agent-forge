"""Structured logging setup — JSON + colored console output.

Configures ``structlog`` with:
- **Console (stderr):** colored, human-friendly renderer
- **File:** JSON lines with consistent schema
- **API key redaction:** strips known secret patterns before output
"""

from __future__ import annotations

import logging
import re
import sys
from typing import Any

import structlog

from agent_forge.observability.tracing import inject_trace_context

# ---------------------------------------------------------------------------
# API Key Redaction
# ---------------------------------------------------------------------------

# Patterns that likely represent API keys / tokens.
_SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"AIza[0-9A-Za-z\-_]{35}"),  # Google / Gemini
    re.compile(r"\bAQ\.[0-9A-Za-z\-_.]{20,}"),  # Google / Gemini (newer key format)
    re.compile(r"sk-[A-Za-z0-9]{20,}"),  # OpenAI
    re.compile(r"sk-ant-[A-Za-z0-9\-]{20,}"),  # Anthropic
    re.compile(r"key-[A-Za-z0-9]{20,}"),  # Generic key-* tokens
    re.compile(r"ghp_[A-Za-z0-9]{36,}"),  # GitHub PAT
    re.compile(r"ghs_[A-Za-z0-9]{36,}"),  # GitHub App token
    re.compile(r"glpat-[A-Za-z0-9\-_]{20,}"),  # GitLab PAT
]

REDACTED = "***REDACTED***"


def _redact_string(value: str) -> str:
    """Replace any substring matching a known secret pattern."""
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub(REDACTED, value)
    return value


def redact_text(value: str) -> str:
    """Return ``value`` with substrings shaped like API keys or tokens replaced.

    Args:
        value: Text that may contain a credential.

    Returns:
        The text with each match replaced by ``REDACTED``.
    """
    return _redact_string(value)


def _redact_value(value: Any) -> Any:
    """Recursively redact secrets in strings, lists, and dicts."""
    if isinstance(value, str):
        return _redact_string(value)
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_redact_value(item) for item in value)
    return value


def redact_secrets(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """structlog processor that redacts API key patterns from all values."""
    return {key: _redact_value(val) for key, val in event_dict.items()}


# ---------------------------------------------------------------------------
# Logger Setup
# ---------------------------------------------------------------------------

_CONFIGURED = False

LIBRARY_LOGGER = "agent_forge"
"""The stdlib logger every Agent Forge module logs under."""


def setup_logging(
    *,
    level: str = "INFO",
    log_file: str = "",
    console_format: str = "text",
    library: bool = False,
) -> None:
    """Configure structlog + stdlib logging for the entire application.

    Call once at startup (CLI entrypoint).  Subsequent calls are no-ops.

    Args:
        level: Log level name (DEBUG, INFO, WARNING, ERROR).
        log_file: Path to a JSON-lines log file.  Empty string ⇒ no file.
        console_format: ``"text"`` for colored console, ``"json"`` for JSON.
        library: Configure Agent Forge as a library inside another program
            (the Python SDK). The root logger is left alone: handlers go on the
            ``agent_forge`` logger, whose level is set only if the host has not
            set one. When the host already configured logging (the root logger
            has handlers), no console handler is added and records propagate
            to the host's handlers.
    """
    global _CONFIGURED
    if _CONFIGURED:
        return
    _CONFIGURED = True

    numeric_level = getattr(logging, level.upper(), logging.INFO)

    # --- shared structlog processors (run before final rendering) ----------
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        inject_trace_context,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
        redact_secrets,
    ]

    # --- stdlib logger setup -----------------------------------------------
    root = logging.getLogger()
    add_console = True
    if library:
        target = logging.getLogger(LIBRARY_LOGGER)
        if target.level == logging.NOTSET:
            target.setLevel(numeric_level)
        add_console = not root.handlers
        # With our own console handler, stop records also reaching Python's
        # last-resort handler; otherwise let the host's handlers get them.
        target.propagate = not add_console
    else:
        target = root
        root.setLevel(numeric_level)

    # Console handler (stderr), unless the host program already logs somewhere
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(numeric_level)
    if add_console:
        target.addHandler(console_handler)

    # File handler (JSON lines) — optional
    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)  # capture everything to file

        # File always renders JSON
        file_formatter = structlog.stdlib.ProcessorFormatter(
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.JSONRenderer(),
            ],
            foreign_pre_chain=shared_processors,
        )
        file_handler.setFormatter(file_formatter)
        target.addHandler(file_handler)

    # Console formatter
    console_renderer: Any
    if console_format == "json":
        console_renderer = structlog.processors.JSONRenderer()
    else:
        console_renderer = structlog.dev.ConsoleRenderer()

    console_formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            console_renderer,
        ],
        foreign_pre_chain=shared_processors,
    )
    console_handler.setFormatter(console_formatter)

    # --- structlog configuration -------------------------------------------
    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )


# ---------------------------------------------------------------------------
# Public Logger Factory
# ---------------------------------------------------------------------------


def get_logger(component: str) -> Any:
    """Return a structlog logger pre-bound with ``component``.

    Usage::

        from agent_forge.observability import get_logger
        logger = get_logger("agent_core")
        logger.info("iteration_started", iteration=1, max_iterations=25)
    """
    return structlog.get_logger(component=component)


def reset_logging() -> None:
    """Reset logging configuration. Intended **only** for tests."""
    global _CONFIGURED
    _CONFIGURED = False
    root = logging.getLogger()
    root.handlers.clear()
    library = logging.getLogger(LIBRARY_LOGGER)
    library.handlers.clear()
    library.setLevel(logging.NOTSET)
    library.propagate = True
    structlog.reset_defaults()
