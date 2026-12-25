"""Invites, people and what a role allows (RFC-018, #875)."""

from __future__ import annotations

import json
import stat
from typing import TYPE_CHECKING

import pytest

from agent_forge.config import load_config
from agent_forge.people import PeopleError, PeopleStore, Person, authorize

if TYPE_CHECKING:
    from pathlib import Path


def _person(role: str) -> Person:
    return Person(id="p1", name="Ben", role=role)


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        ("collaborator", {"view", "stop", "drive"}),
        ("viewer", {"view", "stop"}),
        ("owner-typo", set()),
    ],
)
def test_a_role_allows_its_actions_and_nothing_else(role: str, allowed: set[str]) -> None:
    actions = ("view", "stop", "drive", "terminal", "admin", "not-an-action")
    assert {a for a in actions if authorize(_person(role), a)} == allowed


def test_the_owner_may_do_everything_and_a_viewer_stops_only_if_the_owner_says_so() -> None:
    assert all(authorize(None, action) for action in ("view", "drive", "terminal", "admin"))
    assert authorize(_person("viewer"), "stop") is True
    assert authorize(_person("viewer"), "stop", viewer_can_stop=False) is False
    assert authorize(_person("collaborator"), "stop", viewer_can_stop=False) is True


def test_an_invite_works_once_and_the_file_keeps_no_secret(tmp_path: Path) -> None:
    path = tmp_path / "people.json"
    store = PeopleStore(path)
    invite = store.invite("  Ben  ", "collaborator", ceiling="review")

    person, secret = store.redeem(invite.token)
    assert (person.name, person.role, person.ceiling) == ("Ben", "collaborator", "review")
    assert store.by_secret(secret) == person
    assert store.get(person.id) == person
    with pytest.raises(PeopleError):
        store.redeem(invite.token)

    saved = path.read_text(encoding="utf-8")
    assert invite.token not in saved
    assert secret not in saved
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_wrong_expired_or_removed_invite_lets_nobody_in(tmp_path: Path) -> None:
    store = PeopleStore(tmp_path / "people.json")
    with pytest.raises(PeopleError):
        store.redeem("not-a-token")
    with pytest.raises(PeopleError):
        store.redeem("")

    expired = store.invite("Cy", "viewer", expires_in=0.01)
    data = json.loads(store.path.read_text(encoding="utf-8"))
    data["invites"][0]["expires_at"] = 1.0
    store.path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(PeopleError):
        store.redeem(expired.token)

    removed = store.invite("Dee", "viewer")
    assert [i.name for i in store.open_invites()] == ["Dee"]
    assert store.remove("Dee") is True
    with pytest.raises(PeopleError):
        store.redeem(removed.token)


def test_removing_a_person_ends_their_access_at_once(tmp_path: Path) -> None:
    store = PeopleStore(tmp_path / "people.json")
    person, secret = store.redeem(store.invite("Ben", "viewer").token)
    # Another process, such as the terminal, removes the person.
    assert PeopleStore(store.path).remove(person.id) is True
    assert store.by_secret(secret) is None
    assert store.get(person.id) is None
    assert store.remove(person.id) is False


def test_bad_invites_are_refused(tmp_path: Path) -> None:
    store = PeopleStore(tmp_path / "people.json")
    for name, role, ceiling in (
        ("Ben", "owner", "review"),
        ("Ben", "admin", "review"),
        ("Ben", "viewer", "everything"),
        ("", "viewer", "review"),
        ("x" * 61, "viewer", "review"),
    ):
        with pytest.raises(PeopleError):
            store.invite(name, role, ceiling=ceiling)
    assert store.open_invites() == []


def test_a_damaged_file_or_row_lets_nobody_in(tmp_path: Path) -> None:
    path = tmp_path / "people.json"
    store = PeopleStore(path)
    path.write_text("{not json", encoding="utf-8")
    assert store.people() == []
    rows = [
        {"id": "a", "name": "Eve", "role": "owner", "ceiling": "full", "secret_hash": "x"},
        {"id": "b", "name": "Eve", "role": "viewer", "ceiling": "review"},
        "nonsense",
    ]
    path.write_text(json.dumps({"people": rows, "invites": rows}), encoding="utf-8")
    assert store.people() == []
    assert store.open_invites() == []


def test_a_project_file_cannot_turn_sharing_on(tmp_path: Path) -> None:
    project = tmp_path / "agent-forge.toml"
    project.write_text("[multiplayer]\nenabled = true\n", encoding="utf-8")
    user = tmp_path / "user.toml"
    user.write_text("", encoding="utf-8")
    assert load_config(project_path=project, user_path=user).multiplayer.enabled is False

    user.write_text("[multiplayer]\nenabled = true\n", encoding="utf-8")
    assert load_config(project_path=project, user_path=user).multiplayer.enabled is True
