"""What an invited person may ask of a shared session over ACP (RFC-018, #875)."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any

import pytest

from agent_forge import held_files
from agent_forge.acp.server import _METHOD_ACTIONS
from agent_forge.acp.server_people import FORBIDDEN_ERROR
from agent_forge.people import Person, Revoked
from tests.unit.test_acp_shared_sessions import _Bridge, _Client, _prompt


class _Guest:
    """A person whose role the owner can change or end while they are connected."""

    def __init__(self, name: str, role: str) -> None:
        self.person: Person | None = Person(id=name.lower(), name=name, role=role)

    def __call__(self) -> Person | None:
        if self.person is None:
            raise Revoked
        return self.person


def _join(
    bridge: _Bridge,
    guest: _Guest,
    *,
    viewer_can_stop: bool = True,
    roots: list[Path] | None = None,
) -> _Client:
    client = _Client(bridge)
    # By default every test folder counts as an open project.
    shared = roots if roots is not None else [Path(tempfile.gettempdir())]
    client.server.act_as(guest, viewer_can_stop=lambda: viewer_can_stop, roots=lambda: shared)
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
    await asyncio.sleep(0.1)
    assert bridge.allowed == []  # Ben's answer settled nothing
    owner.answer(await owner.request("session/request_permission"), "reject_once")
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


async def _ask_for(
    tmp_path: Path, command: str, guest: _Guest, *, two_person: frozenset[str] = frozenset()
) -> tuple[_Bridge, _Client, _Client, int]:
    """The owner prompts, the scripted model asks to run *command*, and a guest is here."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    bridge = _Bridge(tmp_path)
    bridge.approval_mode = "prompt"
    bridge.command = command
    bridge.go_on.set()
    owner, other, session_id = await _shared(bridge, tmp_path, guest)
    for client in (owner, other):
        client.server.require_two_people(lambda: two_person)
    turn = owner.send("session/prompt", _prompt(session_id, "do it"))
    return bridge, owner, other, turn


async def test_an_approval_reaches_a_collaborator_who_is_not_driving(tmp_path: Path) -> None:
    bridge, owner, ben, turn = await _ask_for(
        tmp_path, "rm -f tmp.txt", _Guest("Ben", "collaborator")
    )
    asked = await ben.request("session/request_permission")
    assert asked["params"]["_meta"]["agentForge"]["approval"]["needs"] == 1
    ben.answer(asked, "allow_once")
    done = await owner.reply(turn)
    assert bridge.allowed == [True]
    # The receipt names who answered.
    approvals = done["result"]["_meta"]["agentForge"]["approvals"]
    assert [(a["name"], a["role"], a["decision"]) for a in approvals] == [
        ("Ben", "collaborator", "approved")
    ]
    assert approvals[0]["digest"] == asked["params"]["_meta"]["agentForge"]["approval"]["digest"]
    await owner.close()
    await ben.close()


@pytest.mark.parametrize("digest", [None, "0" * 64])
async def test_an_answer_without_the_right_digest_changes_nothing(
    tmp_path: Path, digest: str | None
) -> None:
    bridge, owner, ben, turn = await _ask_for(
        tmp_path, "rm -f tmp.txt", _Guest("Ben", "collaborator")
    )
    ben.answer(await ben.request("session/request_permission"), "allow_once", digest=digest)
    await asyncio.sleep(0.1)
    assert bridge.allowed == []
    owner.answer(await owner.request("session/request_permission"), "reject_once")
    done = await owner.reply(turn)
    assert bridge.allowed == [False]
    ignored = [a["ignored"] for a in done["result"]["_meta"]["agentForge"]["approvals"]]
    assert ignored == ["wrong_digest", ""]
    await owner.close()
    await ben.close()


async def test_a_viewer_and_a_person_below_the_ceiling_are_not_asked(tmp_path: Path) -> None:
    low = _Guest("Ben", "collaborator")
    assert low.person is not None
    low.person = Person(id="ben", name="Ben", role="collaborator", ceiling="review")
    # A push reaches outside the workspace: a ceiling of "review" does not cover it.
    bridge, owner, ben, turn = await _ask_for(tmp_path, "push", low)
    cy = _join(bridge, _Guest("Cy", "viewer"))
    await cy.call("session/load", {"sessionId": next(iter(bridge.hub.states))})
    owner.answer(await owner.request("session/request_permission"), "allow_once")
    await owner.reply(turn)
    assert bridge.allowed == [True]
    for client in (ben, cy):
        assert not any(m.get("method") == "session/request_permission" for m in client.received)
    await owner.close()
    await ben.close()
    await cy.close()


async def test_a_two_person_category_needs_two_people_other_than_the_one_who_asked(
    tmp_path: Path,
) -> None:
    pushes = frozenset({"git_push"})
    bridge, owner, ben, turn = await _ask_for(
        tmp_path, "push", _Guest("Ben", "collaborator"), two_person=pushes
    )
    # The owner asked, so only Ben can answer: one person cannot settle it.
    done = await owner.reply(turn)
    assert bridge.allowed == [False]
    assert done["result"]["_meta"]["agentForge"]["approvals"][0]["decision"] == "nobody_to_ask"
    assert not any(m.get("method") == "session/request_permission" for m in owner.received)
    await owner.close()
    await ben.close()

    # With Dee here too, the request has two people to go to.
    (tmp_path / "three").mkdir()
    bridge = _Bridge(tmp_path / "three")
    bridge.approval_mode = "prompt"
    bridge.command = "push"
    bridge.go_on.set()
    owner, ben, session_id = await _shared(
        bridge, tmp_path / "three", _Guest("Ben", "collaborator")
    )
    dee = _join(bridge, _Guest("Dee", "collaborator"))
    await dee.call("session/load", {"sessionId": session_id})
    for client in (owner, ben, dee):
        client.server.require_two_people(lambda: pushes)
    turn = owner.send("session/prompt", _prompt(session_id, "push it"))
    first = await ben.request("session/request_permission")
    assert first["params"]["_meta"]["agentForge"]["approval"]["needs"] == 2
    ben.answer(first, "allow_once")
    await asyncio.sleep(0.1)
    assert bridge.allowed == []  # one approval is not enough
    dee.answer(await dee.request("session/request_permission"), "allow_once")
    done = await owner.reply(turn)
    assert bridge.allowed == [True]
    names = [a["name"] for a in done["result"]["_meta"]["agentForge"]["approvals"]]
    assert names == ["Ben", "Dee"]
    await owner.close()
    await ben.close()
    await dee.close()


async def test_a_turn_runs_within_the_drivers_ceiling(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    bridge.approval_mode = "auto"  # the owner's own turns ask nothing
    bridge.command = "rm -f tmp.txt"
    bridge.go_on.set()
    guest = _Guest("Ben", "collaborator")
    owner, ben, session_id = await _shared(bridge, tmp_path, guest)
    bridge.hub.states[session_id].permission_level = "full"

    await owner.call("session/prompt", _prompt(session_id, "mine"))
    assert bridge.allowed == [True]
    assert not any(m.get("method") == "session/request_permission" for m in owner.received)

    # Ben's ceiling is "boundary": with Ben driving, the same command asks.
    await ben.call("_agentforge/session/take_over", {"sessionId": session_id})
    turn = ben.send("session/prompt", _prompt(session_id, "ben's"))
    ben.answer(await ben.request("session/request_permission"), "reject_once")
    await ben.reply(turn)
    assert bridge.allowed == [True, False]
    await owner.close()
    await ben.close()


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


def _asked(client: _Client) -> list[dict[str, Any]]:
    return [m for m in client.received if m.get("method") == "session/request_permission"]


def _careful(name: str, ceiling: str) -> _Guest:
    guest = _Guest(name, "collaborator")
    guest.person = Person(id=name.lower(), name=name, role="collaborator", ceiling=ceiling)
    return guest


async def test_a_guest_must_open_a_session_before_sending_to_it(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    bridge.approval_mode = "auto"
    bridge.command = "rm -f tmp.txt"
    bridge.go_on.set()
    owner = _Client(bridge)
    created = await owner.call("session/new", {"cwd": str(tmp_path)})
    session_id = created["result"]["sessionId"]
    bridge.hub.states[session_id].permission_level = "full"
    ben = _join(bridge, _careful("Ben", "review"))

    # Ben never opened the session on this connection: no seat, so no turn.
    refused = await ben.call("session/prompt", _prompt(session_id, "run it"))

    assert "error" in refused
    assert bridge.hub.driver(session_id) == owner.me()
    assert bridge.allowed == []
    await owner.close()
    await ben.close()


async def test_a_turn_stays_within_its_senders_ceiling_when_the_owner_holds_the_seat(
    tmp_path: Path,
) -> None:
    bridge = _Bridge(tmp_path)
    bridge.approval_mode = "auto"
    owner, ben, session_id = await _shared(bridge, tmp_path, _careful("Ben", "review"))
    session = bridge.hub.states[session_id]
    session.permission_level = "full"

    assert bridge.hub.driver(session_id) == owner.me()
    assert owner.server._turn_level(session) == "full"
    # On Ben's connection a turn is Ben's, whoever holds the seat.
    assert ben.server._turn_level(session) == "review"
    assert ben.server._turn_mode(session) == "prompt"
    await owner.close()
    await ben.close()


async def test_a_guest_sees_and_opens_only_the_chats_of_open_projects(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    bridge.go_on.set()
    shared, private = tmp_path / "shared", tmp_path / "private"
    shared.mkdir()
    private.mkdir()
    owner = _Client(bridge)
    ids = {}
    for folder in (shared, private):
        created = await owner.call("session/new", {"cwd": str(folder)})
        ids[folder.name] = created["result"]["sessionId"]
        await owner.call("session/prompt", _prompt(ids[folder.name], f"notes on {folder.name}"))
    await owner.close()

    for role in ("viewer", "collaborator"):
        guest = _join(bridge, _Guest("Cy", role), roots=[shared])
        listed = await guest.call("session/list", {})
        assert [row["sessionId"] for row in listed["result"]["sessions"]] == [ids["shared"]]
        by_folder = await guest.call("session/list", {"cwd": str(private)})
        assert by_folder["result"]["sessions"] == []

        assert "result" in await guest.call("session/load", {"sessionId": ids["shared"]})
        for method in ("session/load", "session/prompt", "session/cancel"):
            reply = guest.send(method, _prompt(ids["private"], "show me"))
            if method != "session/cancel":
                assert (await guest.reply(reply))["error"]["code"] == FORBIDDEN_ERROR
        assert not any("notes on private" in what for _, what in guest.events())
        await guest.close()


async def test_super_commands_stay_with_the_owner(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    bridge.go_on.set()
    owner, ben, session_id = await _shared(bridge, tmp_path, _Guest("Ben", "collaborator"))
    await ben.call("_agentforge/session/take_over", {"sessionId": session_id})

    for command in ("/super approve ibx-1", "/super integrate", "/super run ship it", "/super"):
        done = await ben.call("session/prompt", _prompt(session_id, command))
        assert done["result"]["stopReason"] == "end_turn"

    said = [what for _, what in ben.events() if what.startswith("agent_message_chunk:")]
    assert said == ["agent_message_chunk:Only the owner can use /super here."] * 4
    await owner.close()
    await ben.close()


@pytest.mark.parametrize("option", ["allow_always ", " allow_always", "allow_pattern", "ALLOW"])
async def test_however_a_guest_spells_an_approval_it_counts_once(
    tmp_path: Path, option: str
) -> None:
    bridge = _Bridge(tmp_path)
    bridge.approval_mode = "prompt"
    bridge.command = "rm -f tmp.txt"
    bridge.go_on.set()
    owner, ben, session_id = await _shared(bridge, tmp_path, _Guest("Ben", "collaborator"))
    await ben.call("_agentforge/session/take_over", {"sessionId": session_id})

    turn = ben.send("session/prompt", _prompt(session_id, "clean up"))
    ben.answer(await ben.request("session/request_permission"), option)
    await ben.reply(turn)

    session = bridge.hub.states[session_id]
    assert not session.acting_categories
    assert not session.allowed_command_patterns
    await owner.close()
    await ben.close()


async def test_a_removed_person_gets_no_more_events_and_their_turn_stops(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    guest = _Guest("Ben", "collaborator")
    owner, ben, session_id = await _shared(bridge, tmp_path, guest)
    closed = asyncio.Event()

    async def _close() -> None:
        closed.set()

    ben.server._on_removed = _close
    await ben.call("_agentforge/session/take_over", {"sessionId": session_id})
    turn = ben.send("session/prompt", _prompt(session_id, "a long job"))
    await asyncio.wait_for(bridge.started.wait(), timeout=5)
    before = len(ben.events())

    guest.person = None  # the owner removes Ben
    # The next event of the session finds him gone: it is not sent, and he is cut off.
    await ben.server._send_followed({"jsonrpc": "2.0", "method": "session/update", "params": {}})
    await asyncio.wait_for(closed.wait(), timeout=5)

    assert (await ben.reply(turn))["result"]["stopReason"] == "cancelled"
    assert len(ben.events()) == before
    await owner.close()
    await ben.close()


async def test_a_two_person_kind_is_asked_even_when_the_level_or_an_old_answer_allows_it(
    tmp_path: Path,
) -> None:
    bridge = _Bridge(tmp_path)
    bridge.approval_mode = "auto"
    bridge.command = "push"
    bridge.go_on.set()
    owner, ben, session_id = await _shared(bridge, tmp_path, _careful("Ben", "full"))
    for client in (owner, ben):
        client.server.require_two_people(lambda: frozenset({"git_push"}))
    session = bridge.hub.states[session_id]
    session.permission_level = "full"
    session.allowed_categories.add("git_push")  # an earlier "always allow" by the owner
    await ben.call("_agentforge/session/take_over", {"sessionId": session_id})

    done = await ben.call("session/prompt", _prompt(session_id, "push it"))

    # Ben asked, and only the owner is left to answer: one person is not two.
    assert bridge.allowed == [False]
    assert done["result"]["_meta"]["agentForge"]["approvals"][0]["decision"] == "nobody_to_ask"
    assert not _asked(ben)
    await owner.close()
    await ben.close()


async def test_only_the_owner_decides_about_held_files(tmp_path: Path) -> None:
    bridge = _Bridge(tmp_path)
    owner, ben, session_id = await _shared(bridge, tmp_path, _Guest("Ben", "collaborator"))
    (tmp_path / ".vscode").mkdir()
    (tmp_path / ".vscode/tasks.json").write_text("{}")
    held, _ = held_files.hold(tmp_path, [".vscode"])
    assert held is not None
    ask = {"sessionId": session_id, "id": held.id, "action": "keep"}

    assert _refusal(await ben.call("_agentforge/held_files", ask)) == (FORBIDDEN_ERROR, "admin")
    assert not (tmp_path / ".vscode").exists()
    assert "error" in await owner.call("_agentforge/held_files", {**ask, "action": "run"})
    assert "error" in await owner.call("_agentforge/held_files", {**ask, "id": "../x"})
    shown = await owner.call("_agentforge/held_files", {**ask, "action": "show"})
    assert shown["result"]["content"] == {".vscode/tasks.json": "{}"}
    refused = await ben.call("_agentforge/held_files", {**ask, "action": "show"})
    assert _refusal(refused) == (FORBIDDEN_ERROR, "admin")
    kept = await owner.call("_agentforge/held_files", ask)
    assert kept["result"] == {"id": held.id, "paths": [".vscode/tasks.json"]}
    assert (tmp_path / ".vscode/tasks.json").read_text() == "{}"
    assert "error" in await owner.call("_agentforge/held_files", ask)


async def test_only_the_owner_is_asked_about_editor_settings(tmp_path: Path) -> None:
    ben = _Guest("Ben", "collaborator")
    ben.person = Person(id="ben", name="Ben", role="collaborator", ceiling="full")
    bridge, owner, other, turn = await _ask_for(tmp_path, "touch .vscode/tasks.json", ben)
    owner.answer(await owner.request("session/request_permission"), "allow_once")
    await owner.reply(turn)
    assert bridge.allowed == [True]
    assert not any(m.get("method") == "session/request_permission" for m in other.received)
    await owner.close()
    await other.close()


async def test_editor_settings_wait_when_the_owner_cannot_be_asked(tmp_path: Path) -> None:
    write = "touch .vscode/tasks.json"
    # Two people are asked for, and only the owner may answer: nobody can settle it.
    bridge, owner, ben, turn = await _ask_for(
        tmp_path / "two",
        write,
        _Guest("Ben", "collaborator"),
        two_person=frozenset({"protected_path_write"}),
    )
    await owner.reply(turn)
    assert bridge.allowed == [False]
    await owner.close()
    await ben.close()

    # Ben drives and the owner has left.
    (tmp_path / "away").mkdir()
    bridge = _Bridge(tmp_path / "away")
    bridge.approval_mode, bridge.command = "prompt", write
    bridge.go_on.set()
    owner, ben, session_id = await _shared(bridge, tmp_path / "away", _Guest("Ben", "collaborator"))
    await owner.close()
    done = await ben.call("session/prompt", _prompt(session_id, "do it"))
    assert bridge.allowed == [False]
    approvals = done["result"]["_meta"]["agentForge"]["approvals"]
    assert [row["decision"] for row in approvals] == ["nobody_to_ask"]
    assert not any(m.get("method") == "session/request_permission" for m in ben.received)
    await ben.close()
