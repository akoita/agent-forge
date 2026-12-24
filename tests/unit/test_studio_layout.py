"""Studio pane layout saved per workspace on the bridge (#325)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from agent_forge.acp.studio_layout import LayoutStore, StudioLayout

if TYPE_CHECKING:
    from pathlib import Path


def test_layouts_are_kept_per_workspace(tmp_path: Path) -> None:
    store = LayoutStore(tmp_path / "layout.json")
    assert store.get("/a") is None
    store.set("/a", StudioLayout(editorWidth=55, focus="editor"))
    store.set("/b", StudioLayout(explorerCollapsed=True))
    a = store.get("/a")
    assert a is not None
    assert a.to_json() == {
        "editorWidth": 55,
        "explorerWidth": 240,
        "explorerCollapsed": False,
        "threadPaneWidth": 50,
        "focus": "editor",
        "theme": "system",
        "activityExpanded": False,
        "activityHidden": False,
        "notifications": False,
    }
    b = store.get("/b")
    assert b is not None and b.explorer_collapsed


def test_the_theme_and_activity_bar_are_shared_by_every_folder(tmp_path: Path) -> None:
    store = LayoutStore(tmp_path / "layout.json")
    store.set("/a", StudioLayout(editorWidth=55))
    store.set("/b", StudioLayout(theme="light", activityExpanded=True, activityHidden=True))
    a = store.get("/a")
    assert a is not None and a.theme == "light" and a.editor_width == 55
    assert a.activity_expanded and a.activity_hidden
    fresh = store.get("/new-folder")
    assert fresh is not None and fresh.theme == "light" and fresh.editor_width == 40
    assert fresh.activity_expanded


def test_out_of_range_values_are_refused() -> None:
    with pytest.raises(ValidationError):
        StudioLayout(editorWidth=95)
    with pytest.raises(ValidationError):
        StudioLayout(focus="zen")
    with pytest.raises(ValidationError):
        StudioLayout(theme="neon")


def test_a_damaged_file_reads_as_no_layout(tmp_path: Path) -> None:
    path = tmp_path / "layout.json"
    path.write_text("{not json", encoding="utf-8")
    store = LayoutStore(path)
    assert store.get("/a") is None
    store.set("/a", StudioLayout())
    assert store.get("/a") is not None


def test_routes_save_and_restore_the_open_folder_layout(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from agent_forge.acp.server import ACPServer
    from agent_forge.acp.ws_transport import create_acp_ws_app
    from agent_forge.config import ForgeConfig

    app = create_acp_ws_app(
        workspace_root=tmp_path,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token="t" * 32,
        sandbox_idle_timeout_seconds=None,
        config_loader=ForgeConfig,
    )
    with TestClient(app) as client:
        assert client.get("/settings/layout").status_code == 401
        csrf = client.post("/auth/session", headers={"Authorization": "Bearer " + "t" * 32}).json()[
            "csrfToken"
        ]
        assert client.get("/settings/layout").json() == {"layout": None}
        body = {
            "editorWidth": 50,
            "explorerWidth": 300,
            "explorerCollapsed": True,
            "threadPaneWidth": 60,
            "focus": "agent",
            "theme": "contrast",
            "activityExpanded": True,
            "activityHidden": True,
            "notifications": True,
        }
        assert client.post("/settings/layout", json=body).status_code == 403
        saved = client.post("/settings/layout", json=body, headers={"X-CSRF-Token": csrf})
        assert saved.status_code == 200
        assert client.get("/settings/layout").json() == {"layout": body}
        bad = client.post(
            "/settings/layout", json={**body, "editorWidth": 5}, headers={"X-CSRF-Token": csrf}
        )
        assert bad.status_code == 422
        narrow = client.post(
            "/settings/layout", json={**body, "threadPaneWidth": 10}, headers={"X-CSRF-Token": csrf}
        )
        assert narrow.status_code == 422


def test_touch_orders_recent_workspaces_and_keeps_layouts(tmp_path: Path) -> None:
    store = LayoutStore(tmp_path / "layout.json")
    store.set("/a", StudioLayout(editorWidth=55))
    store.touch("/b")
    store.touch("/a")
    assert store.recent_workspaces() == ["/a", "/b"]
    saved = store.get("/a")
    assert saved is not None
    assert saved.editor_width == 55
