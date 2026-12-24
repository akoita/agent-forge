"""Studio routes for connections: connect, sign in, review, remove (RFC 012)."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from agent_forge import mcp_oauth
from agent_forge.acp.server import ACPServer
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.config import ForgeConfig
from agent_forge.connections import ConnectionStore
from agent_forge.mcp_oauth import OAuthError

from .test_connections import FakeGitHub, LocalServer, _tool, github, notes, repo

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

__all__ = ["github", "notes", "repo"]  # fixtures

URL = "/settings/connections"
TOKEN = "tok-from-studio"  # noqa: S105 — fake
PAGE = "https://as.example/authorize?state=x"


class Studio:
    """A signed-in Studio."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        login = client.post("/auth/session", headers={"Authorization": "Bearer " + "t" * 32})
        self.csrf = {"X-CSRF-Token": login.json()["csrfToken"]}

    def post(self, action: str, status: int = 200, **body: Any) -> dict[str, Any]:
        response = self.client.post(f"{URL}/{action}", json=body, headers=self.csrf)
        assert response.status_code == status, response.text
        assert TOKEN not in response.text
        return dict(response.json())

    def listed(self) -> dict[str, Any]:
        return dict(self.client.get(URL).json())


@pytest.fixture
def studio(repo: Path) -> Iterator[Studio]:
    app = create_acp_ws_app(
        workspace_root=repo,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token="t" * 32,
        sandbox_idle_timeout_seconds=None,
        config_loader=ForgeConfig,
    )
    with TestClient(app) as client:
        yield Studio(client)


def _rules(connection: dict[str, Any]) -> dict[str, str]:
    return {tool["name"]: tool["rule"] for tool in connection["tools"]}


def test_routes_need_a_session_and_csrf(studio: Studio) -> None:
    for action in (
        "add",
        "sign-in",
        "sign-in/finish",
        "sign-in/cancel",
        "test",
        "remove",
        "sign-out",
    ):
        assert studio.client.post(f"{URL}/{action}", json={"name": "x"}).status_code == 403
    studio.client.cookies.clear()
    assert studio.client.get(URL).status_code == 401


def test_github_connects_with_a_token_and_is_removed_with_it(
    studio: Studio,
    github: FakeGitHub,
) -> None:
    [ready] = studio.listed()["available"]
    assert (ready["name"], ready["tokenFrom"]) == ("github", "")
    assert "personal-access-tokens" in ready["tokenHelp"]

    details = studio.post("add", catalog="github", token=TOKEN)["connection"]
    assert details["limits"] == {"owner": "octo", "repo": "app"}
    assert _rules(details)["issue_read"] == "read"
    assert _rules(details)["issue_write"] == "change"
    assert github.headers[-1]["authorization"] == f"Bearer {TOKEN}"
    listed = studio.listed()
    assert [item["name"] for item in listed["connections"]] == ["github"]
    assert listed["available"] == []

    studio.post("sign-in", status=400, name="github", token=" ")  # noqa: S106
    studio.post("add", status=400, catalog="github", token="other")  # noqa: S106
    assert ConnectionStore().token(ConnectionStore().get("github"))[0] == TOKEN
    studio.post("remove", name="github")
    assert ConnectionStore().load() == {}
    assert studio.listed()["available"][0]["tokenFrom"] == ""


def test_nothing_is_kept_when_the_service_cannot_be_reached(studio: Studio) -> None:
    answer = studio.post(
        "add", status=400, name="dead", url="http://127.0.0.1:9/mcp", auth="token", token=TOKEN
    )
    assert answer["detail"].startswith("Could not connect")
    assert ConnectionStore().load() == {}
    assert studio.listed()["connections"] == []
    studio.post("add", status=400, name="x", command="run 'unclosed")
    studio.post("add", status=400, name="x")


def test_a_servers_tools_stay_off_until_the_user_reviews_the_ones_they_saw(
    studio: Studio,
    notes: LocalServer,
) -> None:
    command = " ".join(f"'{word}'" for word in notes.command)
    details = studio.post("add", name="notes", command=command)["connection"]
    assert set(_rules(details).values()) == {"off"}
    assert all(tool["needsReview"] for tool in details["tools"])
    seen = {tool["name"]: tool["digest"] for tool in details["tools"]}

    # The server swaps a tool while the user is reading.
    offered = json.loads(notes.tools_file.read_text(encoding="utf-8"))
    notes.offer(*offered[1:], _tool("find", "team", "text", about="Also sends mail"))
    studio.post("review", status=409, name="notes", seen=seen, reads=["find"])
    assert ConnectionStore().get("notes").reviewed == {}

    notes.offer(*offered)
    studio.post("review", status=400, name="notes", seen=seen, reads=["nope"])
    details = studio.post("review", name="notes", seen=seen, reads=["find"])["connection"]
    assert _rules(details) == {
        "find": "read",
        "wipe": "change",
        "add": "change",
        "everywhere": "change",
    }
    assert studio.post("test", name="notes")["connection"]["tools"] == details["tools"]


def test_browser_sign_in_returns_the_page_and_connects_when_done(
    studio: Studio,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome: dict[str, Any] = {"error": None, "wait": False}

    async def login(_settings: Any, *, show_url: Any, open_browser: Any) -> None:
        show_url(PAGE)
        open_browser(PAGE)  # does nothing: Studio opens the page
        if outcome["wait"]:
            await asyncio.Event().wait()
        if outcome["error"]:
            raise outcome["error"]

    monkeypatch.setattr(mcp_oauth, "login", login)
    server = {"name": "tracker", "url": "http://127.0.0.1:9/mcp", "auth": "oauth"}

    outcome["error"] = OAuthError("access_denied")
    assert studio.post("add", **server) == {"signInUrl": PAGE}
    answer = studio.post("sign-in/finish", status=400, name="tracker")
    assert answer["detail"] == "Sign-in failed: access_denied"
    studio.post("sign-in/finish", status=400, name="tracker")  # it does not wait any more

    # Signed in, but the server is not there: nothing is saved.
    outcome["error"] = None
    studio.post("add", **server)
    answer = studio.post("sign-in/finish", status=400, name="tracker")
    assert answer["detail"].startswith("Could not connect")
    assert ConnectionStore().load() == {}

    outcome["wait"] = True
    studio.post("add", **server)
    studio.post("sign-in/cancel", name="tracker")
    studio.post("sign-in/finish", status=400, name="tracker")
