"""Invited people on the Studio bridge: sign-in and what each route allows (#875)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

pytest.importorskip("fastapi")

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent_forge.acp import ACPServer
from agent_forge.acp.ws_people import http_action
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.agent.session import SessionStore
from agent_forge.config import ForgeConfig
from agent_forge.people import PeopleStore

if TYPE_CHECKING:
    from pathlib import Path

_TOKEN = "test-bridge-token-for-people"  # noqa: S105 - test fixture token
_OWNER = {"Authorization": f"Bearer {_TOKEN}"}


class _Studio:
    """A bridge with sharing on, its people file, and the owner's settings."""

    def __init__(self, tmp_path: Path, *, enabled: bool = True, proxy: bool = True) -> None:
        self.cfg = ForgeConfig()
        self.cfg.multiplayer.enabled = enabled
        self.cfg.multiplayer.behind_tls_proxy = proxy
        self.repo = tmp_path / "repo"
        self.repo.mkdir(parents=True, exist_ok=True)
        (self.repo / "notes.txt").write_text("hello", encoding="utf-8")
        self.people = PeopleStore(tmp_path / "people.json")
        store = SessionStore(base_dir=tmp_path / "sessions")
        self.app = create_acp_ws_app(
            workspace_root=self.repo,
            server_factory=lambda: ACPServer(config=self.cfg, session_store=store),
            bearer_token=_TOKEN,
            rate_limit_requests=10_000,
            config_loader=lambda: self.cfg,
            people=self.people,
        )
        self.app.state.people_gate.settings = lambda: self.cfg.multiplayer

    def guest(self, role: str, name: str = "Ben") -> tuple[TestClient, dict[str, str]]:
        """A browser that redeemed an invite; returns it with its CSRF header."""
        # As behind the HTTPS proxy: the person cookie is marked Secure.
        client = TestClient(self.app, base_url="https://testserver")
        invite = self.people.invite(name, role)
        signed_in = client.post("/auth/invite", json={"token": invite.token})
        assert signed_in.status_code == 200, signed_in.text
        assert signed_in.json()["person"]["role"] == role
        return client, {"X-CSRF-Token": signed_in.json()["csrfToken"]}


def test_an_invite_signs_a_browser_in_as_that_person_once(tmp_path: Path) -> None:
    studio = _Studio(tmp_path)
    invite = studio.people.invite("Ben", "viewer")
    browser = TestClient(studio.app)

    assert browser.post("/auth/invite", json={"token": "x" * 43}).status_code == 401
    signed_in = browser.post("/auth/invite", json={"token": invite.token})
    assert signed_in.json()["person"]["name"] == "Ben"
    assert browser.get("/workspace/tree").status_code == 200
    # The link is used up: a second browser gets nothing.
    assert (
        TestClient(studio.app).post("/auth/invite", json={"token": invite.token}).status_code == 401
    )


def test_invites_are_refused_while_sharing_is_off_or_the_link_would_travel_in_clear(
    tmp_path: Path,
) -> None:
    off = _Studio(tmp_path / "off", enabled=False)
    token = off.people.invite("Ben", "viewer").token
    assert TestClient(off.app).post("/auth/invite", json={"token": token}).status_code == 403
    assert len(off.people.open_invites()) == 1

    # TestClient is not a loopback address, and this bridge has no TLS in front.
    clear = _Studio(tmp_path / "clear", proxy=False)
    token = clear.people.invite("Ben", "viewer").token
    assert TestClient(clear.app).post("/auth/invite", json={"token": token}).status_code == 403
    assert len(clear.people.open_invites()) == 1


def test_a_viewer_reads_and_a_collaborator_also_writes_files(tmp_path: Path) -> None:
    studio = _Studio(tmp_path)
    write = {"path": "notes.txt", "content": "changed"}

    viewer, csrf = studio.guest("viewer", "Cy")
    assert viewer.get("/workspace/file", params={"path": "notes.txt"}).status_code == 200
    refused = viewer.post("/workspace/file", json=write, headers=csrf)
    assert refused.status_code == 403
    assert "viewer" in refused.json()["detail"]
    assert (studio.repo / "notes.txt").read_text(encoding="utf-8") == "hello"

    collaborator, csrf = studio.guest("collaborator")
    assert collaborator.post("/workspace/file", json=write, headers=csrf).status_code == 200
    assert (studio.repo / "notes.txt").read_text(encoding="utf-8") == "changed"


@pytest.mark.parametrize("role", ["viewer", "collaborator"])
def test_a_guest_reaches_nothing_that_belongs_to_the_owner(tmp_path: Path, role: str) -> None:
    studio = _Studio(tmp_path)
    guest, csrf = studio.guest(role)
    for path in ("/settings/provider-keys", "/settings/connections", "/workspace/browse"):
        assert guest.get(path).status_code == 403, path
    for path in (
        "/workspace/open",
        "/settings/provider-keys/save",
        "/settings/connections/add",
        "/workspace/super/dispatch",
        "/preview/forward",
        "/preview/rerun",
        "/settings/layout",
    ):
        assert guest.post(path, json={}, headers=csrf).status_code == 403, path
    with pytest.raises(WebSocketDisconnect) as closed, guest.websocket_connect("/ws/terminal"):
        pass
    assert closed.value.code == 4403


def test_a_guest_session_never_becomes_the_owners(tmp_path: Path) -> None:
    studio = _Studio(tmp_path)
    guest, _ = studio.guest("viewer")

    resumed = guest.post("/auth/session/resume")
    assert resumed.status_code == 200
    assert resumed.json()["person"]["role"] == "viewer"
    assert guest.get("/settings/provider-keys").status_code == 403

    # With the session gone, the person cookie signs the same person in again.
    guest.cookies.delete("af_acp_session")
    assert guest.get("/workspace/tree").status_code == 401
    back = guest.post("/auth/session/resume")
    assert back.json()["person"]["role"] == "viewer"
    assert guest.get("/settings/provider-keys").status_code == 403

    owner = TestClient(studio.app).post("/auth/session", headers=_OWNER)
    assert owner.json()["person"] is None


def test_removing_a_person_or_turning_sharing_off_ends_their_access(tmp_path: Path) -> None:
    studio = _Studio(tmp_path)
    ben, _ = studio.guest("viewer", "Ben")
    cy, _ = studio.guest("viewer", "Cy")

    assert studio.people.remove("Ben") is True
    assert ben.get("/workspace/tree").status_code == 401
    assert ben.post("/auth/session/resume").status_code == 401
    with pytest.raises(WebSocketDisconnect) as closed, ben.websocket_connect("/ws/acp"):
        pass
    assert closed.value.code == 4401
    assert cy.get("/workspace/tree").status_code == 200

    studio.cfg.multiplayer.enabled = False
    assert cy.get("/workspace/tree").status_code == 401
    assert cy.post("/auth/session/resume").status_code == 401
    assert TestClient(studio.app).get("/workspace/tree", headers=_OWNER).status_code == 200


def test_a_guest_acts_as_themselves_on_the_agent_connection(tmp_path: Path) -> None:
    studio = _Studio(tmp_path)
    guest, _ = studio.guest("viewer", "Cy")

    def _call(ws: Any, req_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        ws.send_json({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        while True:
            message = ws.receive_json()
            if message.get("id") == req_id:
                return message  # type: ignore[no-any-return]

    with guest.websocket_connect("/ws/acp") as ws:
        assert "result" in _call(ws, 1, "initialize", {"protocolVersion": 1})
        # Naming another person in the message changes nothing: identity is the sign-in.
        forged = {"cwd": str(studio.repo), "_meta": {"agentForge": {"person": "owner"}}}
        refused = _call(ws, 2, "session/new", forged)
        assert refused["error"]["data"] == {
            "reason": "forbidden",
            "action": "admin",
            "role": "viewer",
        }


def _queue(studio: _Studio) -> list[str]:
    """Three open decisions in the bridge's project; returns their ids, oldest first."""
    import asyncio
    import subprocess

    from agent_forge.orchestration.person_queue import person_queue
    from agent_forge.orchestration.super_agent_store import load_super_ledger
    from tests.unit.test_person_queue import _ledger_with_three_owners

    subprocess.run(["git", "init", "-q", str(studio.repo)], check=True)  # noqa: S603, S607
    ledger, _ = load_super_ledger(studio.repo.resolve())
    asyncio.run(_ledger_with_three_owners(ledger, studio.repo.resolve()))
    return [entry.item.item_id for entry in person_queue(ledger)]


def _person_with(studio: _Studio, name: str, ceiling: str) -> tuple[TestClient, dict[str, str]]:
    client = TestClient(studio.app)
    invite = studio.people.invite(name, "collaborator", ceiling=ceiling)
    signed_in = client.post("/auth/invite", json={"token": invite.token})
    return client, {"X-CSRF-Token": signed_in.json()["csrfToken"]}


def test_the_team_queue_knows_who_asks_and_who_may_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    studio = _Studio(tmp_path)
    first, second, third = _queue(studio)
    ben, ben_csrf = _person_with(studio, "Ben", "boundary")
    eve, eve_csrf = _person_with(studio, "Eve", "review")
    cy, cy_csrf = studio.guest("viewer", "Cy")
    base = "/workspace/super/threads/inbox"

    # Ben assigns the first item to himself; the queue then says it is his.
    assigned = ben.post(f"{base}/{first}/assign", json={"owners": ["Ben"]}, headers=ben_csrf)
    assert assigned.status_code == 200, assigned.text
    rows = {row["item_id"]: row for row in ben.get("/workspace/super/threads").json()["inbox"]}
    assert (rows[first]["owners"], rows[first]["mine"], rows[first]["assigned_by"]) == (
        ["Ben"],
        True,
        "Ben",
    )
    assert rows[second]["mine"] is False
    assert all(row["can_answer"] for row in rows.values())
    # Eve's ceiling is "review": she sees the queue and may not answer an approval.
    for_eve = eve.get("/workspace/super/threads").json()["inbox"]
    assert [row["can_answer"] for row in for_eve] == [False, False, False]
    assert all(row["can_assign"] for row in for_eve)
    for_cy = cy.get("/workspace/super/threads").json()["inbox"]
    assert not any(row["can_answer"] or row["can_assign"] for row in for_cy)

    answer = {"decision": "reject"}
    assert eve.post(f"{base}/{first}/resolve", json=answer, headers=eve_csrf).status_code == 403
    assert cy.post(f"{base}/{first}/resolve", json=answer, headers=cy_csrf).status_code == 403
    assert (
        cy.post(f"{base}/{first}/assign", json={"owners": ["Cy"]}, headers=cy_csrf).status_code
        == 403
    )
    old = {"item_id": second, "decision": "reject", "note": ""}
    assert eve.post("/workspace/super/inbox/resolve", json=old, headers=eve_csrf).status_code == 403
    assert len(ben.get("/workspace/super/threads").json()["inbox"]) == 3

    done = ben.post(f"{base}/{first}/resolve", json=answer, headers=ben_csrf)
    assert done.status_code == 200, done.text
    assert [row["item_id"] for row in done.json()["inbox"]] == [second, third]
    # Starting a fix thread stays with the owner.
    assert ben.post(f"{base}/{second}/fix", headers=ben_csrf).status_code == 403


def test_every_route_is_closed_to_guests_unless_the_table_opens_it() -> None:
    assert http_action("POST", "/some/new/route") == "admin"
    assert http_action("GET", "/some/new/route") == "admin"
    assert http_action("DELETE", "/workspace/file") == "drive"
    assert http_action("GET", "/workspace/tree") == "view"
    assert http_action("POST", "/auth/invite") is None


def test_the_route_table_matches_the_routes_the_bridge_has(tmp_path: Path) -> None:
    studio = _Studio(tmp_path)
    opened: dict[str, set[str]] = {"view": set(), "drive": set()}
    for route in studio.app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods:
            action = http_action(method, route.path)
            if action in opened:
                opened[action].add(f"{method} {route.path}")
    # What a guest may change through plain routes, in full. Review any addition.
    assert opened["drive"] == {
        "POST /workspace/super/inbox/resolve",
        "POST /workspace/super/threads/inbox/{item_id}/assign",
        "POST /workspace/super/threads/inbox/{item_id}/resolve",
        "POST /workspace/file",
        "POST /workspace/memory/add",
        "POST /workspace/memory/clear",
        "POST /workspace/memory/remove",
        "POST /workspace/memory/suggestion",
    }
    assert all(entry.startswith("GET ") for entry in opened["view"])
    assert not any("provider-keys" in e or "connections" in e for e in opened["view"])


def test_the_person_cookie_is_secure_behind_https_and_a_forwarded_request_is_not_local(
    tmp_path: Path,
) -> None:
    behind = _Studio(tmp_path / "behind")
    signed_in = TestClient(behind.app).post(
        "/auth/invite", json={"token": behind.people.invite("Ben", "viewer").token}
    )
    person_cookie = next(
        value for value in signed_in.headers.get_list("set-cookie") if "af_acp_person" in value
    )
    assert "Secure" in person_cookie
    assert "HttpOnly" in person_cookie

    # No HTTPS, and a proxy on the same computer passes the request on: refused.
    plain = _Studio(tmp_path / "plain", proxy=False)
    gate = plain.app.state.people_gate
    assert gate.may_sign_in_from("127.0.0.1") is True
    assert gate.may_sign_in_from("127.0.0.1", forwarded=True) is False
    passed_on = TestClient(plain.app).post(
        "/auth/invite",
        json={"token": plain.people.invite("Cy", "viewer").token},
        headers={"X-Forwarded-For": "203.0.113.9"},
    )
    assert passed_on.status_code == 403
