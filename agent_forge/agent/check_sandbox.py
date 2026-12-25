"""Which sandbox ran the independent check, as receipts and reports record it.

The record comes from the sandbox object that ran the check, not from the
settings, and holds no file paths: receipts go into pull request descriptions.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox

#: What a receipt says for a check recorded without its sandbox.
NOT_RECORDED = "sandbox not recorded"

_NAMES = ("backend", "label", "runtime", "mounts")
_MAX_CHARS = 100


def sandbox_record(
    sandbox: Sandbox, earlier: dict[str, str] | None = None
) -> dict[str, str] | None:
    """The record of a check once the started *sandbox* has run part of it.

    One check can start several sandboxes. A record that says the folders were
    not confirmed stays, so a later start cannot hide an earlier one.
    """
    if earlier and earlier.get("mounts") == "unconfirmed":
        return earlier
    return clean_sandbox_record(sandbox.describe()) or earlier


def after_comparison(
    check: dict[str, str] | None, compared: dict[str, str] | None
) -> dict[str, str] | None:
    """The check's record once the original tests were compared.

    The comparison is not the check, so it never renames the record. It only
    adds that the folders were not confirmed.
    """
    if not check or check.get("mounts") or (compared or {}).get("mounts") != "unconfirmed":
        return check
    label = check.get("label") or check.get("backend", "sandbox")
    return {**check, "label": f"{label}, folders not confirmed", "mounts": "unconfirmed"}


def clean_sandbox_record(data: object) -> dict[str, str] | None:
    """Keep only the path-free facts of a sandbox description or saved record.

    A launcher is kept by its file name. Any other value that looks like a path
    is left out.
    """
    if not isinstance(data, Mapping):
        return None
    record: dict[str, str] = {}
    for key in (*_NAMES, "launcher"):
        value = data.get(key)
        if not isinstance(value, str):
            continue
        if key == "launcher":
            value = PurePath(value.replace("\\", "/")).name
        value = " ".join(value.replace("`", "'").split())[:_MAX_CHARS]
        if value and "/" not in value and "\\" not in value:
            record[key] = value
    return record or None


def sandbox_phrase(data: object) -> str:
    """The words a receipt puts on the check's line."""
    record = clean_sandbox_record(data) or {}
    name = record.get("label") or record.get("backend")
    return f"in {name}" if name else NOT_RECORDED
