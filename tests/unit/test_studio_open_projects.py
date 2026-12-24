"""Studio opens again what was open before a restart (ADR-065)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi.testclient import TestClient

from agent_forge.acp.server import ACPServer
from agent_forge.acp.studio_open_projects import OpenProjects
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.acp.ws_workspace import MAX_OPEN_PROJECTS, WorkspaceHolder

if TYPE_CHECKING:
    from pathlib import Path

_TOKEN = "test-token"  # noqa: S105
_ORIGIN = {"Origin": "http://127.0.0.1:5173"}


def _start(restore: bool = True) -> tuple[TestClient, dict[str, str]]:
    """Start a bridge, as Studio does after it was closed, and sign in."""
    app = create_acp_ws_app(
        workspace_root=None,
        server_factory=lambda: ACPServer(),
        bearer_token=_TOKEN,
        allowed_origins=[_ORIGIN["Origin"]],
        restore_projects=restore,
    )
    client = TestClient(app, headers=_ORIGIN)
    login = client.post("/auth/session", headers={"Authorization": f"Bearer {_TOKEN}"})
    return client, {"X-CSRF-Token": login.json()["csrfToken"]}


def _folders(tmp_path: Path, *names: str) -> list[str]:
    for name in names:
        (tmp_path / name).mkdir()
    return [str((tmp_path / name).resolve()) for name in names]


def _open(client: TestClient, csrf: dict[str, str], *roots: str) -> None:
    for root in roots:
        assert client.post("/workspace/open", json={"path": root}, headers=csrf).status_code == 200


def _shown(
    client: TestClient, csrf: dict[str, str], root: str, session: str, active: bool = False
) -> int:
    body = {"path": root, "sessionId": session, "active": active}
    return client.post("/workspace/projects/shown", json=body, headers=csrf).status_code


def _projects(client: TestClient) -> dict[str, Any]:
    listing: dict[str, Any] = client.get("/workspace/projects").json()
    return listing


def test_a_restart_opens_the_same_projects_and_conversations(tmp_path: Path) -> None:
    alpha, beta, gone = _folders(tmp_path, "alpha", "beta", "gone")
    client, csrf = _start()
    _open(client, csrf, alpha, beta, gone)
    scratch = client.post("/workspace/scratch", headers=csrf).json()["workspaceRoot"]
    assert _shown(client, csrf, beta, "sess_b") == 200
    assert _shown(client, csrf, alpha, "sess_a", active=True) == 200
    # A page that reconnects opens its projects again; that puts none on screen.
    _open(client, csrf, beta)
    _shown(client, csrf, beta, "sess_b2")
    (tmp_path / "gone").rmdir()

    listing = _projects(_start()[0])
    assert listing["projects"] == [
        {"root": alpha, "name": "alpha", "session": "sess_a"},
        {"root": beta, "name": "beta", "session": "sess_b2"},
        {"root": scratch, "name": "Conversations", "scratch": True},
    ]
    assert listing["defaultProject"] == alpha


def test_a_closed_project_stays_closed(tmp_path: Path) -> None:
    alpha, beta = _folders(tmp_path, "alpha", "beta")
    client, csrf = _start()
    _open(client, csrf, alpha, beta)
    _shown(client, csrf, beta, "sess_b", active=True)
    client.post("/workspace/projects/close", json={"path": beta}, headers=csrf)
    assert _shown(client, csrf, beta, "sess_b") == 404

    listing = _projects(_start()[0])
    assert [p["root"] for p in listing["projects"]] == [alpha]
    assert listing["defaultProject"] == alpha


def test_a_studio_started_on_a_named_folder_leaves_the_saved_projects_alone(
    tmp_path: Path,
) -> None:
    alpha, beta = _folders(tmp_path, "alpha", "beta")
    client, csrf = _start()
    _open(client, csrf, alpha)
    named, named_csrf = _start(restore=False)
    assert _projects(named)["projects"] == []
    _open(named, named_csrf, beta)
    # A reload of its page still finds the conversation.
    _shown(named, named_csrf, beta, "sess_b")
    assert _projects(named)["projects"][0]["session"] == "sess_b"
    assert [p["root"] for p in _projects(_start()[0])["projects"]] == [alpha]


def test_saying_what_is_shown_needs_the_csrf_header(tmp_path: Path) -> None:
    (alpha,) = _folders(tmp_path, "alpha")
    client, csrf = _start()
    _open(client, csrf, alpha)
    assert _shown(client, {}, alpha, "sess_a") == 403


def test_an_unreadable_file_or_too_many_projects_do_not_stop_the_start(tmp_path: Path) -> None:
    path = tmp_path / "open.json"
    for text in ("not json", "[]", '{"projects": [{"root": 3}]}', '{"projects": [{"root": "x"}]}'):
        path.write_text(text, encoding="utf-8")
        holder = WorkspaceHolder(None)
        OpenProjects(holder, persist=True, path=path).restore()
        assert holder.projects == []

    roots = _folders(tmp_path, *(f"p{i}" for i in range(MAX_OPEN_PROJECTS)))
    holder = WorkspaceHolder(None)
    for root in roots:
        holder.open(root)
    OpenProjects(holder, persist=True, path=path).save()
    again = WorkspaceHolder(tmp_path)
    OpenProjects(again, persist=True, path=path).restore()
    assert len(again.projects) == MAX_OPEN_PROJECTS
