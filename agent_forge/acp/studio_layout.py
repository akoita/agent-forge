"""Studio pane layout, saved per workspace on the bridge host (#325).

Studio keeps nothing in browser storage, so pane sizes, the focus mode and the theme live
in a small JSON file next to the other Agent Forge settings. Keys are workspace
paths; a folder with no saved layout gets Studio's defaults.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Request  # noqa: TC002 - FastAPI reads route annotations at runtime
from pydantic import BaseModel, Field, ValidationError

if TYPE_CHECKING:
    from fastapi import FastAPI

    from agent_forge.acp.ws_transport import ACPTransportAuth

#: Environment variable that moves the layout file.
LAYOUT_FILE_ENV = "AGENT_FORGE_STUDIO_LAYOUT_FILE"
_DEFAULT_PATH = Path.home() / ".agent-forge" / "studio-layout.json"
_MAX_WORKSPACES = 200


#: Settings saved once for every folder rather than per folder.
_SHARED_FIELDS = ("theme", "activityExpanded", "activityHidden", "notifications")


class StudioLayout(BaseModel):
    """What Studio restores for a folder. Out-of-range values are refused."""

    editor_width: int = Field(default=40, ge=20, le=70, alias="editorWidth")
    explorer_width: int = Field(default=240, ge=160, le=480, alias="explorerWidth")
    explorer_collapsed: bool = Field(default=False, alias="explorerCollapsed")
    #: Open-thread pane beside the Super-Agent chat, percent of the split.
    thread_pane_width: int = Field(default=50, ge=25, le=75, alias="threadPaneWidth")
    #: "agent" keeps the conversation primary; "editor" gives files the room.
    focus: str = Field(default="agent", pattern="^(agent|editor)$")
    #: Colour theme; "system" follows the OS light, dark and contrast settings.
    theme: str = Field(default="system", pattern="^(system|dark|light|contrast)$")
    #: Activity bar shows labels beside its icons.
    activity_expanded: bool = Field(default=False, alias="activityExpanded")
    #: Activity bar is hidden; a top bar button brings it back.
    activity_hidden: bool = Field(default=False, alias="activityHidden")
    #: Browser notifications when a turn ends or needs the user (#344).
    notifications: bool = False

    model_config = {"populate_by_name": True}

    def to_json(self) -> dict[str, Any]:
        """Return the camelCase form Studio uses."""
        return self.model_dump(by_alias=True)


def default_layout_path() -> Path:
    """Return the layout file path, honouring ``AGENT_FORGE_STUDIO_LAYOUT_FILE``."""
    override = os.environ.get(LAYOUT_FILE_ENV, "").strip()
    return Path(override).expanduser() if override else _DEFAULT_PATH


class LayoutStore:
    """Reads and atomically rewrites the layout file."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else None

    @property
    def path(self) -> Path:
        """The file in use (resolved on each call so the env override applies)."""
        return self._path or default_layout_path()

    def _read(self) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        """Return the per-folder layouts and the settings shared by every folder."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}, {}
        if not isinstance(raw, dict):
            return {}, {}
        layouts = raw.get("layouts")
        shared = {key: raw[key] for key in _SHARED_FIELDS if key in raw}
        return (layouts if isinstance(layouts, dict) else {}), shared

    def get(self, workspace: str) -> StudioLayout | None:
        """Return the saved layout for *workspace*, with the shared settings, or ``None``."""
        layouts, shared = self._read()
        entry = layouts.get(workspace)
        if not isinstance(entry, dict) and not shared:
            return None
        merged = dict(entry) if isinstance(entry, dict) else {}
        merged.update(shared)
        try:
            return StudioLayout.model_validate(merged)
        except ValidationError:
            return None

    def recent_workspaces(self) -> list[str]:
        """Folders with a saved layout, most recently used first."""
        layouts, _ = self._read()
        return list(reversed(layouts))

    def touch(self, workspace: str, first: StudioLayout | None = None) -> None:
        """Mark *workspace* as just used, keeping its saved layout.

        ``first`` is the layout a folder starts with when it has none saved.
        """
        layouts, shared = self._read()
        entry = layouts.get(workspace)
        start = first.to_json() if first is not None else {}
        merged = dict(entry) if isinstance(entry, dict) else start
        merged.update(shared)
        try:
            layout = StudioLayout.model_validate(merged)
        except ValidationError:
            layout = StudioLayout()
        self.set(workspace, layout)

    def set(self, workspace: str, layout: StudioLayout) -> None:
        """Save *layout* for *workspace*, keeping the most recent folders only.

        The theme and the activity bar width are saved once for every folder.
        """
        layouts, _ = self._read()
        layouts.pop(workspace, None)
        layouts[workspace] = layout.to_json()
        while len(layouts) > _MAX_WORKSPACES:
            layouts.pop(next(iter(layouts)))
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".studio-layout-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                data = layout.to_json()
                shared = {key: data[key] for key in _SHARED_FIELDS}
                json.dump({"version": 1, **shared, "layouts": layouts}, handle, indent=2)
            os.replace(tmp_name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise


def register_layout_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    store: LayoutStore,
    workspace_root: Any,
) -> None:
    """Add ``GET /settings/layout`` and ``POST /settings/layout``.

    Args:
        app: The bridge app.
        auth: Session and CSRF checks.
        store: Where layouts live.
        workspace_root: Callable returning the open folder, or ``None``.
    """

    def _key() -> str:
        root = workspace_root()
        return str(root) if root is not None else ""

    @app.get("/settings/layout")
    async def get_layout(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        saved = store.get(_key())
        return {"layout": saved.to_json() if saved else None}

    @app.post("/settings/layout")
    async def save_layout(request: Request, body: StudioLayout) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        store.set(_key(), body)
        return {"layout": body.to_json()}
