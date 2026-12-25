"""The Studio projects a transport serves, and host folder browsing."""

from __future__ import annotations

import contextlib
import contextvars
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from agent_forge.acp.scratch import is_conversation_folder, scratch_root
from agent_forge.acp.workspace import WorkspaceBridge
from agent_forge.host_programs import sandbox_can_write

if TYPE_CHECKING:
    from collections.abc import Iterator


_logger = logging.getLogger(__name__)


_NO_WORKSPACE_DETAIL = "No workspace is open. Open a folder first."
_MAX_BROWSE_ENTRIES = 500


# The project a request works in, set from its ``project`` query parameter.
_request_project: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "agent_forge_studio_project", default=None
)
PROJECT_QUERY_KEY = "project"
#: Header naming the project; its value is URL-encoded so any path fits.
PROJECT_HEADER = "x-agent-forge-project"
_PROJECT_NOT_OPEN_DETAIL = "That project is not open in Studio. Open its folder again."
# Cap on projects kept open at once; each one keeps a file watcher and sessions.
MAX_OPEN_PROJECTS = 12


class WorkspaceHolder:
    """Holds the project folders Studio has open, and which one a request uses.

    Studio keeps several projects open at once. Each request names its project
    with the ``project`` query parameter; :meth:`scope` binds it for the
    request, so routes resolve the bridge per request. A request that names no
    project uses the one opened or shown last, which keeps single-project
    clients working.
    """

    def __init__(self, root: str | Path | None, *, browse_start: str | Path | None = None) -> None:
        self._bridges: dict[Path, WorkspaceBridge] = {}
        # Folders of conversations without a project, served while their parent is open.
        self._conversations: dict[Path, WorkspaceBridge] = {}
        self._default: Path | None = None
        if root is not None:
            sandbox_can_write(root)
            bridge = WorkspaceBridge(root)
            self._bridges[bridge.root] = bridge
            self._default = bridge.root
        start = Path(browse_start).expanduser() if browse_start is not None else Path.home()
        self._browse_start = start.resolve()

    @property
    def projects(self) -> list[Path]:
        """Roots of the open projects, oldest first."""
        return list(self._bridges)

    @property
    def default_root(self) -> Path | None:
        """The project used by requests that name none: the one opened or shown last."""
        return self._default

    @property
    def bridge(self) -> WorkspaceBridge | None:
        """The bridge of this request's project, or ``None`` when no folder is open."""
        scoped = _request_project.get()
        key = scoped if scoped is not None else self._default
        if key is None:
            return None
        return self._bridges.get(key) or self._conversations.get(key)

    @property
    def root(self) -> Path | None:
        """Root of this request's project, or ``None`` when no folder is open."""
        bridge = self.bridge
        return bridge.root if bridge is not None else None

    @property
    def project_root(self) -> Path | None:
        """Like :attr:`root`, with one answer for every conversation without a project."""
        root = self.root
        return scratch_root() if root is not None and is_conversation_folder(root) else root

    @property
    def suggested_path(self) -> Path:
        """Folder the Studio picker starts from: the open workspace, else the launch folder."""
        root = self.project_root
        return root if root is not None and root != scratch_root() else self._browse_start

    def require(self) -> WorkspaceBridge:
        """Return this request's project bridge or raise HTTP 409 when none is open."""
        bridge = self.bridge
        if bridge is None:
            raise HTTPException(status_code=409, detail=_NO_WORKSPACE_DETAIL)
        return bridge

    def find(self, raw_path: str) -> Path | None:
        """Return the open project root matching ``raw_path``, or ``None``."""
        try:
            target = _absolute_host_path(raw_path)
        except ValueError:
            return None
        if target in self._bridges:
            return target
        if scratch_root() not in self._bridges or not is_conversation_folder(target):
            return None
        if not target.is_dir():
            self._conversations.pop(target, None)
            return None
        if target not in self._conversations:
            self._conversations[target] = WorkspaceBridge(target)
        return target

    @contextlib.contextmanager
    def scope(self, raw_path: str | None) -> Iterator[None]:
        """Bind the project named by ``raw_path`` for the code run inside.

        Raises:
            LookupError: If ``raw_path`` names a folder that is not open.
        """
        if not raw_path:
            yield
            return
        root = self.find(raw_path)
        if root is None:
            raise LookupError(_PROJECT_NOT_OPEN_DETAIL)
        token = _request_project.set(root)
        try:
            yield
        finally:
            _request_project.reset(token)

    def open(self, raw_path: str, *, create: bool = False) -> WorkspaceBridge:
        """Open ``raw_path`` as a project, creating it first when ``create`` is set.

        Projects already open stay open. Opening one that is open makes it the
        default again.

        Raises:
            ValueError: If the path is relative, the filesystem root, missing
                (without ``create``), or not a directory, or if too many
                projects are open.
        """
        target = _absolute_host_path(raw_path)
        if target == Path(target.anchor):
            msg = "Refusing to open the filesystem root as a workspace."
            raise ValueError(msg)
        if not target.exists():
            if not create:
                msg = f"Folder does not exist: {target}"
                raise ValueError(msg)
            target.mkdir(parents=True, exist_ok=True)
        if not target.is_dir():
            msg = f"Not a folder: {target}"
            raise ValueError(msg)
        # Before any host program is looked up for this project.
        sandbox_can_write(target)
        bridge = self._bridges.get(target)
        if bridge is None:
            if len(self._bridges) >= MAX_OPEN_PROJECTS:
                msg = (
                    f"Studio already has {MAX_OPEN_PROJECTS} projects open. "
                    "Close one before opening another."
                )
                raise ValueError(msg)
            bridge = WorkspaceBridge(target)
            self._bridges[bridge.root] = bridge
        self._default = bridge.root
        return bridge

    def require_open(self, raw_path: str) -> Path:
        """Return the root of the open project at ``raw_path``.

        Raises:
            LookupError: If no open project matches ``raw_path``.
        """
        root = self.find(raw_path)
        if root is None or root not in self._bridges:
            raise LookupError(_PROJECT_NOT_OPEN_DETAIL)
        return root

    def show(self, raw_path: str) -> Path:
        """Make the open project at ``raw_path`` the default and return its root.

        Raises:
            LookupError: If no open project matches ``raw_path``.
        """
        self._default = self.require_open(raw_path)
        return self._default

    def close(self, raw_path: str) -> Path:
        """Close the open project at ``raw_path`` and return its root.

        Raises:
            LookupError: If no open project matches ``raw_path``.
        """
        root = self.require_open(raw_path)
        del self._bridges[root]
        if root == scratch_root():
            self._conversations.clear()
        if self._default == root:
            self._default = next(reversed(self._bridges), None)
        return root


def _absolute_host_path(raw_path: str) -> Path:
    cleaned = raw_path.strip()
    if not cleaned or "\x00" in cleaned:
        msg = "Folder path must not be empty."
        raise ValueError(msg)
    candidate = Path(cleaned).expanduser()
    if not candidate.is_absolute():
        msg = f"Use an absolute folder path (for example ~/projects/app): {raw_path!r}"
        raise ValueError(msg)
    return candidate.resolve()


def _list_host_directories(raw_path: str) -> dict[str, Any]:
    """List the visible subfolders of a host folder for the Studio folder picker."""
    target = _absolute_host_path(raw_path)
    if not target.is_dir():
        msg = f"Not a folder: {target}"
        raise ValueError(msg)
    entries: list[dict[str, str]] = []
    truncated = False
    try:
        children = sorted(target.iterdir(), key=lambda item: item.name.lower())
    except PermissionError as exc:
        msg = f"Permission denied: {target}"
        raise ValueError(msg) from exc
    for child in children:
        if child.name.startswith("."):
            continue
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        if len(entries) >= _MAX_BROWSE_ENTRIES:
            truncated = True
            break
        entries.append({"name": child.name, "path": str(child)})
    parent = target.parent if target.parent != target else None
    return {
        "path": str(target),
        "parent": str(parent) if parent is not None else None,
        "entries": entries,
        "truncated": truncated,
    }
