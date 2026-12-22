"""Access levels for interactive sessions (RFC-008).

A level decides which requests need the user. Every level runs inside the
enforced sandbox; a level never moves commands onto the host.

| Level      | Commands in the sandbox      | Boundary crossings (network, ...)  |
| ---------- | ---------------------------- | ---------------------------------- |
| review     | every side-effecting call asks | each one asks                    |
| boundary   | run freely; destructive asks | each one asks                      |
| auto       | run freely; destructive asks | fixed rules allow routine ones     |
| full       | run freely                   | allowed by rule, still proxied     |

Auto uses fixed rules, never a model, because a model reads the same files a
prompt injection lives in.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

PERMISSION_LEVELS: tuple[str, ...] = ("review", "boundary", "auto", "full")
DEFAULT_PERMISSION_LEVEL = "boundary"

#: Name and one-line description shown in the picker.
PERMISSION_LEVEL_INFO: dict[str, tuple[str, str]] = {
    "review": ("Review each step", "Approve every command and edit before it runs."),
    "boundary": (
        "Ask at the boundary",
        "Work freely in the sandbox; ask before network or other access.",
    ),
    "auto": ("Auto", "Allow routine requests by fixed rules; ask about the rest."),
    "full": ("Full access", "Allow network requests without asking. Still sandboxed."),
}

#: Approval-gate mode behind each level.
LEVEL_APPROVAL_MODE: dict[str, str] = {
    "review": "prompt",
    "boundary": "prompt",
    "auto": "prompt",
    "full": "auto",
}

#: Category of the per-step approval that the review level adds.
REVIEW_STEP_CATEGORY = "review_step"

_NETWORK_PREFIX = "sandbox_network_"

#: Commands that only change files inside the workspace; checkpoints undo them.
WORKSPACE_REVERSIBLE_CATEGORIES: frozenset[str] = frozenset(
    {"file_deletion", "git_discard_changes", "git_clean"}
)

#: Lockfiles that pin dependency versions with hashes or checksums.
_HASHED_LOCKFILES: tuple[str, ...] = (
    "uv.lock",
    "poetry.lock",
    "Pipfile.lock",
    "pdm.lock",
    "package-lock.json",
    "npm-shrinkwrap.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lock",
    "Cargo.lock",
    "go.sum",
    "gradle.lockfile",
)


@dataclass(frozen=True)
class AutoGrant:
    """A request a level allowed without asking, recorded for the receipt."""

    category: str
    rule: str
    note: str = ""

    def as_dict(self) -> dict[str, str]:
        """JSON form for the turn-end metadata."""
        out = {"category": self.category, "rule": self.rule}
        if self.note:
            out["note"] = self.note
        return out


def normalize_level(value: Any) -> str:
    """Return *value* as a known level, or raise ``ValueError``."""
    level = str(value or "").strip().lower()
    if level not in PERMISSION_LEVELS:
        msg = f"Unknown access level {value!r}; use {', '.join(PERMISSION_LEVELS)}"
        raise ValueError(msg)
    return level


def level_for_approval_mode(approval_mode: str) -> str:
    """Level that matches a server started with *approval_mode*."""
    return "full" if approval_mode == "auto" else DEFAULT_PERMISSION_LEVEL


def find_hashed_lockfile(work_dir: str | Path | None) -> str:
    """Name of a lockfile with hashes at the top of *work_dir*, or ``""``."""
    if not work_dir:
        return ""
    root = Path(work_dir)
    for name in _HASHED_LOCKFILES:
        if (root / name).is_file():
            return name
    for req in sorted(root.glob("requirements*.txt")):
        try:
            if "--hash=" in req.read_text(encoding="utf-8", errors="ignore"):
                return req.name
        except OSError:
            continue
    return ""


def has_registry_token(work_dir: str | Path | None) -> bool:
    """Whether the folder holds an npm or yarn auth token a command could publish with."""
    if not work_dir:
        return False
    root = Path(work_dir)
    for name in (".npmrc", ".yarnrc", ".yarnrc.yml"):
        try:
            text = (root / name).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "_authToken" in text or "npmAuthToken" in text or "_auth" in text:
            return True
    return False


def decide_by_level(
    level: str,
    category: str,
    work_dir: str | Path | None,
    *,
    reversible: bool = False,
) -> AutoGrant | None:
    """Return a grant when *level* allows a request in *category* without asking.

    ``None`` means the user decides. Rules allow sandbox network requests and,
    when checkpoints can undo them (*reversible*), commands that only delete or
    discard files inside the workspace. Pushes, history rewrites and other
    access always ask.
    """
    if level in ("auto", "full") and reversible and category in WORKSPACE_REVERSIBLE_CATEGORIES:
        return AutoGrant(
            category,
            "Auto allows changes inside the workspace",
            note="a checkpoint can undo it",
        )
    if not category.startswith(_NETWORK_PREFIX):
        return None
    mode = category[len(_NETWORK_PREFIX) :]
    if mode == "off":
        return AutoGrant(category, "Closing the network never needs approval")
    if level == "full":
        return AutoGrant(category, "Full access allows network requests")
    if level == "auto" and mode == "registries":
        if has_registry_token(work_dir):
            # A token in the folder would let a command publish through the
            # registry host, which the proxy cannot tell apart from a download.
            return None
        lockfile = find_hashed_lockfile(work_dir)
        if lockfile:
            return AutoGrant(
                category, "Auto allows package registries", note=f"versions pinned by {lockfile}"
            )
        return AutoGrant(
            category,
            "Auto allows package registries",
            note="versions not pinned: no lockfile with hashes",
        )
    return None
