"""What an invited person may ask of a shared session over ACP (RFC-018, #875)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp.server import _METHOD_ACTIONS
from agent_forge.acp.server_people import FORBIDDEN_ERROR
from agent_forge.people import Person, Revoked
from tests.unit.test_acp_shared_sessions import _Bridge, _Client, _prompt

if TYPE_CHECKING:
    from pathlib import Path


class _Guest:
    """A person whose role the owner can change or end while they are connected."""

    def __init__(self, name: str, role: str) -> None:
        self.person: Person | None = Person(id=name.lower(), name=name, role=role)

    def __call__(self) -> Person | None:
        if self.person is None:
            raise Revoked
        return self.person


def _join(bridge: _Bridge, guest: _Guest, *, viewer_can_stop: bool = True) -> _Client:
    client = _Client(bridge)
    client.server.act_as(guest, viewer_can_stop=lambda: viewer_can_stop)
    return client


async def _shared(
    bridge: _Bridge, tmp_path: Path, guest: _Guest, **options: Any
) -> tuple[_Client, _Client, str]:
    owner, other = _Client(bridge), _join(bridge, guest, **options)
    created = await owner.call("session/new", {"cwd": str(tmp_path)})
    session_id = created["result"]["sessionId"]
    loaded = await other.call("session/load", {"sessionId": session_id})
    assert "result" in loaded
    return owner, other, session_id


def _refusal(reply: dict[str, Any]) -> tuple[int, str]:
    return reply["error"]["code"], reply["error"]["data"]["action"]


async def test_a_viewer_watches_but_cannot_prompt_take_over_or_change_anything(
    tmp_path: Path,
) -> None:
    bridge = _Bridge(tmp_path)
    bridge.go_on.set()
    owner, cy, session_id = await _shared(bridge, tmp_path, _Guest("Cy", "viewer"))

    assert _refusal(await cy.call("session/prompt", _prompt(session_id, "hi"))) == (
        FORBIDDEN_ERROR,
        "drive",
    )
    for method in ("_agentforge/session/take_over", "session/set_mode", "session/new"):
        reply = await cy.call(method, {"sessionId": session_id, "cwd": str(tmp_path)})
        assert reply["error"]["code"] == FORBIDDEN_ERROR, method
    assert bridge.started.is_set() is False

    done = await owner.call("session/prompt", _prompt(session_id, "from the owner"))
    assert done["result"]["stopReason"] == "end_turn"
    # The viewer saw the owner's turn.
    assert any("first" in what for _, what in cy.events())
    assert owner.presence()["driver"] == owner.me()
    roles = {p["name"]: p["role"] for p in owner.presence()["participants"]}
    assert roles["Cy"] == "viewer"
    assert "owner" in roles.values()
    await owner.close()
    await cy.close()


async def test_a_viewer_who_opens_a_session_first_does_not_get_the_seat(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    owner = _Client(bridge)
    created = await owner.call("session/new", {"cwd": str(tmp_path)})
    session_id = created["result"]["sessionId"]
    cy = _join(bridge, _Guest("Cy", "viewer"))
    await cy.call("session/load", {"sessionId": session_id})
    await owner.close()
    again = _Client(bridge)
    await again.call("session/load", {"sessionId": session_id})

    assert bridge.hub.driver(session_id) != cy.me()
    await cy.close()
    await again.close()


async def test_a_viewer_stops_a_turn_unless_the_owner_turned_that_off(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    owner, cy, session_id = await _shared(bridge, tmp_path, _Guest("Cy", "viewer"))
    turn = owner.send("session/prompt", _prompt(session_id, "long work"))
    await bridge.started.wait()
    cy.send("session/cancel", {"sessionId": session_id})
    assert (await owner.reply(turn))["result"]["stopReason"] == "cancelled"
    await owner.close()
    await cy.close()

    bridge = _Bridge(tmp_path / "second")
    owner, cy, session_id = await _shared(
        bridge, tmp_path, _Guest("Cy", "viewer"), viewer_can_stop=False
    )
    turn = owner.send("session/prompt", _prompt(session_id, "long work"))
    await bridge.started.wait()
    refused = await cy.call("session/cancel", {"sessionId": session_id})
    assert _refusal(refused) == (FORBIDDEN_ERROR, "stop")
    await asyncio.sleep(0.05)
    bridge.go_on.set()
    assert (await owner.reply(turn))["result"]["stopReason"] == "end_turn"
    await owner.close()
    await cy.close()


async def test_a_collaborator_drives_and_answers_once_but_never_always(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    bridge.approval_mode = "prompt"
    bridge.command = "rm -f tmp.txt"
    bridge.go_on.set()
    owner, ben, session_id = await _shared(bridge, tmp_path, _Guest("Ben", "collaborator"))

    await ben.call("_agentforge/session/take_over", {"sessionId": session_id})
    turn = ben.send("session/prompt", _prompt(session_id, "clean up"))
    asked = await ben.request("session/request_permission")
    kinds = {option["kind"] for option in asked["params"]["options"]}
    assert kinds == {"allow_once", "reject_once"}
    # A forged "always" from a collaborator counts as this once only.
    ben.answer(asked, "allow_always")
    assert (await ben.reply(turn))["result"]["stopReason"] == "end_turn"
    assert bridge.allowed == [True]
    session = bridge.hub.states[session_id]
    assert not session.acting_categories
    assert not session.allowed_command_patterns

    for method in ("session/set_mode", "_agentforge/network", "session/new"):
        reply = await ben.call(method, {"sessionId": session_id, "cwd": str(tmp_path)})
        assert _refusal(reply) == (FORBIDDEN_ERROR, "admin"), method
    # A Super-Agent turn starts background threads, which stay with the owner.
    as_super = {**_prompt(session_id, "plan it"), "_meta": {"agentForge": {"role": "supervisor"}}}
    assert _refusal(await ben.call("session/prompt", as_super)) == (FORBIDDEN_ERROR, "admin")
    await owner.close()
    await ben.close()


async def test_the_owner_still_gets_the_always_choices(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    bridge.approval_mode = "prompt"
    bridge.command = "rm -f tmp.txt"
    bridge.go_on.set()
    owner = _Client(bridge)
    session_id = (await owner.call("session/new", {"cwd": str(tmp_path)}))["result"]["sessionId"]
    turn = owner.send("session/prompt", _prompt(session_id, "clean up"))
    asked = await owner.request("session/request_permission")
    assert "allow_always" in {option["kind"] for option in asked["params"]["options"]}
    owner.answer(asked, "allow_once")
    await owner.reply(turn)
    await owner.close()


async def test_a_removed_person_is_refused_and_their_waiting_answer_counts_for_nothing(
    tmp_path: Path,
) -> None:
    bridge = _Bridge(tmp_path)
    bridge.approval_mode = "prompt"
    bridge.command = "rm -f tmp.txt"
    bridge.go_on.set()
    guest = _Guest("Ben", "collaborator")
    owner, ben, session_id = await _shared(bridge, tmp_path, guest)
    await ben.call("_agentforge/session/take_over", {"sessionId": session_id})
    turn = ben.send("session/prompt", _prompt(session_id, "clean up"))
    asked = await ben.request("session/request_permission")

    guest.person = None  # the owner removes Ben while the question waits
    ben.answer(asked, "allow_once")
    await ben.reply(turn)
    assert bridge.allowed == [False]
    refused = await ben.call("session/load", {"sessionId": session_id})
    assert _refusal(refused) == (FORBIDDEN_ERROR, "view")
    await owner.close()
    await ben.close()


async def test_a_guest_cannot_point_a_session_at_another_folder_or_tool(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    owner = _Client(bridge)
    session_id = (await owner.call("session/new", {"cwd": str(tmp_path)}))["result"]["sessionId"]
    ben = _join(bridge, _Guest("Ben", "collaborator"))
    servers = [{"name": "x", "command": "/bin/sh", "args": [], "env": []}]
    await ben.call(
        "session/load", {"sessionId": session_id, "cwd": str(elsewhere), "mcpServers": servers}
    )
    session = bridge.hub.states[session_id]
    assert session.cwd == str(tmp_path)
    assert not session.mcp_servers
    await owner.close()
    await ben.close()


async def test_a_guest_client_is_told_who_it_acts_for_and_the_owner_sees_no_change(
    tmp_path: Path,
) -> None:
    bridge = _Bridge(tmp_path)
    cy, owner = _join(bridge, _Guest("Cy", "viewer")), _Client(bridge)
    told = await cy.call("initialize", {"protocolVersion": 1})
    assert told["result"]["_meta"]["agentForge"]["person"] == {"name": "Cy", "role": "viewer"}
    assert "_meta" not in (await owner.call("initialize", {"protocolVersion": 1}))["result"]
    await cy.close()
    await owner.close()


def test_every_method_a_guest_may_call_is_listed_and_the_rest_need_the_owner() -> None:
    # A method that is not in the table needs "admin": new methods start closed.
    assert set(_METHOD_ACTIONS.values()) == {"view", "stop", "drive"}
    for owner_only in ("session/new", "session/set_mode", "session/set_config_option"):
        assert owner_only not in _METHOD_ACTIONS


@pytest.mark.parametrize("method", ["_agentforge/session/delete", "_agentforge/not_a_method"])
async def test_an_unlisted_method_is_refused_before_it_is_looked_up(
    tmp_path: Path, method: str
) -> None:
    bridge = _Bridge(tmp_path)
    ben = _join(bridge, _Guest("Ben", "collaborator"))
    assert _refusal(await ben.call(method, {})) == (FORBIDDEN_ERROR, "admin")
    await ben.close()
