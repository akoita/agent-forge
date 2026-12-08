"""Where the project folder appears inside the sandbox.

Docker and bubblewrap mount the project at ``/workspace``. The macOS sandbox
cannot remount folders, so there the agent works on the project's real path
(#480). Code that builds or strips workspace paths reads the root from here
instead of assuming ``/workspace``.

The root is a context variable: :func:`use_workspace_root` sets it for one
agent run, and tools also read :attr:`Sandbox.workspace_root` directly.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import posixpath
from contextvars import ContextVar
from typing import TYPE_CHECKING, Final, ParamSpec, TypeVar

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

DEFAULT_WORKSPACE_ROOT: Final[str] = "/workspace"

_ROOT: ContextVar[str] = ContextVar("agent_forge_workspace_root", default=DEFAULT_WORKSPACE_ROOT)


def workspace_root() -> str:
    """The workspace root of the current run (``/workspace`` by default)."""
    return _ROOT.get()


@contextlib.contextmanager
def use_workspace_root(root: str | None) -> Iterator[str]:
    """Set the workspace root for the code inside the ``with`` block."""
    value = normalize_root(root)
    token = _ROOT.set(value)
    try:
        yield value
    finally:
        _ROOT.reset(token)


def normalize_root(root: str | None) -> str:
    """An absolute root without a trailing slash; the default when empty."""
    if not root:
        return DEFAULT_WORKSPACE_ROOT
    cleaned = posixpath.normpath(root)
    if not posixpath.isabs(cleaned):
        msg = f"Workspace root must be absolute: {root!r}"
        raise ValueError(msg)
    return cleaned


def is_under(path: str, root: str | None = None) -> bool:
    """Whether *path* is *root* itself or inside it (never a sibling prefix)."""
    base = normalize_root(root or workspace_root())
    cleaned = posixpath.normpath(path)
    return base == "/" or cleaned == base or cleaned.startswith(base + "/")


def relative_to_root(path: str, root: str | None = None) -> str | None:
    """*path* relative to the root, ``"."`` for the root, else ``None``.

    Paths under the default ``/workspace`` are also accepted, so stored
    transcripts and receipts from earlier runs keep resolving.
    """
    cleaned = posixpath.normpath(path)
    for base in dict.fromkeys((normalize_root(root or workspace_root()), DEFAULT_WORKSPACE_ROOT)):
        if is_under(cleaned, base):
            return posixpath.relpath(cleaned, base)
    return None


def under_root(relative: str, root: str | None = None) -> str:
    """Join a workspace-relative path onto the root."""
    base = normalize_root(root or workspace_root())
    rel = relative.lstrip("/")
    return base if rel in ("", ".") else posixpath.normpath(posixpath.join(base, rel))


def sandbox_root(sandbox: object) -> str:
    """The workspace root a sandbox reports, or the default for test doubles."""
    root = getattr(sandbox, "workspace_root", None)
    if isinstance(root, str) and root.startswith("/"):
        return normalize_root(root)
    return DEFAULT_WORKSPACE_ROOT


_P = ParamSpec("_P")
_R = TypeVar("_R")


def with_sandbox_workspace_root(
    fn: Callable[_P, Awaitable[_R]],
) -> Callable[_P, Awaitable[_R]]:
    """Run an async function with its ``sandbox`` argument's root in context."""
    signature = inspect.signature(fn)

    @functools.wraps(fn)
    async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        bound = signature.bind_partial(*args, **kwargs)
        with use_workspace_root(sandbox_root(bound.arguments.get("sandbox"))):
            return await fn(*args, **kwargs)

    return wrapper
