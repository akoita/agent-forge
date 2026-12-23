"""What Studio has open, kept so that a restart opens it again (ADR-065).

Studio keeps nothing in browser storage, so the open projects, the one on
screen and each one's conversation live in a small JSON file next to the
layout file. A folder that no longer exists is skipped.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent_forge.acp.scratch import ensure_scratch_root, scratch_root
from agent_forge.acp.studio_layout import default_layout_path

if TYPE_CHECKING:
    from fastapi import FastAPI

    from agent_forge.acp.ws_transport import ACPTransportAuth
    from agent_forge.acp.ws_workspace import WorkspaceHolder

_logger = logging.getLogger(__name__)
_FILE_NAME = "studio-open-projects.json"


class _SavedProject(BaseModel):
    root: str
    session: str | None = None


class _SavedState(BaseModel):
    active: str | None = None
    projects: list[_SavedProject] = Field(default_factory=list)


class ShownBody(BaseModel):
    """Body of ``POST /workspace/projects/shown``."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    path: str = Field(min_length=1, max_length=4096)
    session_id: str = Field(min_length=1, max_length=256, alias="sessionId")
    #: This project is the one on screen, not one open in the background.
    active: bool = False


class OpenProjects:
    """Remembers the conversation each project shows, and saves what is open.

    Args:
        workspace: The projects this bridge serves.
        persist: Save to disk and restore from it. Off, a page reload still
            finds each project's conversation, but a restart does not.
        path: The file to use; by default it sits next to the layout file.
    """

    def __init__(
        self, workspace: WorkspaceHolder, *, persist: bool, path: str | Path | None = None
    ) -> None:
        self._workspace = workspace
        self._persist = persist
        self._path = Path(path) if path is not None else None
        self._sessions: dict[str, str] = {}
        self._active: Path | None = None
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        """The file in use."""
        return self._path or default_layout_path().with_name(_FILE_NAME)

    def session(self, root: Path) -> str | None:
        """The conversation the project at *root* showed last, if known."""
        return self._sessions.get(str(root))

    def restore(self) -> None:
        """Open again what was open when Studio last stopped."""
        if not self._persist:
            return
        try:
            saved = _SavedState.model_validate_json(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, ValidationError):
            return
        for project in saved.projects:
            try:
                if project.root == str(scratch_root()):
                    ensure_scratch_root()
                bridge = self._workspace.open(project.root)
            except (OSError, ValueError) as exc:
                _logger.info("Studio project not reopened: %s", exc)
                continue
            if project.session:
                self._sessions[str(bridge.root)] = project.session
        if saved.active:
            with contextlib.suppress(LookupError):
                self._active = self._workspace.show(saved.active)

    def shown(self, raw_path: str, session_id: str, *, active: bool) -> None:
        """Record that the project at *raw_path* shows *session_id*.

        Raises:
            LookupError: If that project is not open.
        """
        root = self._workspace.require_open(raw_path)
        if active:
            self._active = self._workspace.show(raw_path)
        self._sessions[str(root)] = session_id
        self.save()

    def save(self) -> None:
        """Write what is open now. A failure costs only the next restore."""
        if not self._persist:
            return
        with self._lock:
            roots = self._workspace.projects
            # A page that reconnects opens its projects again in any order, so the
            # default may not be the one on screen.
            active = self._active if self._active in roots else self._workspace.default_root
            state = _SavedState(
                active=str(active) if active is not None else None,
                projects=[
                    _SavedProject(root=str(root), session=self.session(root))
                    for root in roots
                ],
            )
            try:
                self._write({"version": 1, **state.model_dump()})
            except OSError as exc:
                _logger.warning("Could not save Studio's open projects: %s", exc)

    def _write(self, data: dict[str, Any]) -> None:
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".studio-open-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
            os.replace(tmp_name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise


def register_shown_route(app: FastAPI, auth: ACPTransportAuth, projects: OpenProjects) -> None:
    """Add ``POST /workspace/projects/shown``: a page says what it has on screen."""

    @app.post("/workspace/projects/shown")
    def project_shown(request: Request, body: ShownBody) -> dict[str, bool]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            projects.shown(body.path, body.session_id, active=body.active)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"saved": True}
