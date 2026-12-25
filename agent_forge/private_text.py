"""Text that came from a command or an error, made safe to keep and to show."""

from __future__ import annotations

import os
import re
from typing import Any

from agent_forge.observability.logger import REDACTED, redact_text

# The sign-in part of an address: ``user:password@`` or ``token@`` after ``scheme://``.
_ADDRESS_SIGN_IN = re.compile(r"(?<=://)[^/\s@]+@")
_SECRET_NAME = re.compile(r"(?i)(API_KEY|_TOKEN|SECRET|PASSWORD|CREDENTIAL)")
# A shorter value is too likely to be an ordinary word in the text.
_MIN_SECRET_CHARS = 8


def _environment_secrets() -> list[str]:
    values = [
        value
        for name, value in os.environ.items()
        if _SECRET_NAME.search(name) and len(value) >= _MIN_SECRET_CHARS
    ]
    # Longest first, so a secret that contains another is masked whole.
    return sorted(values, key=len, reverse=True)


def without_secrets(text: str) -> str:
    """Return *text* with credentials replaced by a mask.

    Three things are masked: the sign-in part of an address, text shaped like
    a known key or token, and the value of each credential in this process's
    environment. Masking a masked text changes nothing.
    """
    if not text:
        return text
    text = _ADDRESS_SIGN_IN.sub(f"{REDACTED}@", text)
    for secret in _environment_secrets():
        text = text.replace(secret, REDACTED)
    return redact_text(text)


# Fields of a stored ticket that hold the output of a command or an error.
_TICKET_TEXT = ("blocked_reason", "verification_summary", "check_failed", "check_output")


def ticket_without_secrets(fields: dict[str, Any]) -> dict[str, Any]:
    """Return a ticket's *fields* with :func:`without_secrets` applied to its failure texts.

    The same texts under ``metadata`` are masked too, so a reason kept in both
    places stays equal.
    """
    masked = dict(fields)
    for key in _TICKET_TEXT:
        if isinstance(masked.get(key), str):
            masked[key] = without_secrets(masked[key])
    metadata = masked.get("metadata")
    if isinstance(metadata, dict):
        masked["metadata"] = ticket_without_secrets(metadata)
    return masked
