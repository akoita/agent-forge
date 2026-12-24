"""The team's queue: identity from sign-in, assignment, answering by role (RFC-018, #876)."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from agent_forge.cli import main as cli_main
from agent_forge.config import ForgeConfig
from agent_forge.orchestration.person_queue import ASSIGNMENT_KEY, person_queue
from agent_forge.orchestration.super_agent import TicketLedger
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.orchestration.team_queue import (
    TeamQueueError,
    asking,
    assign,
    may_answer,
    require_may_answer,
)
from agent_forge.people import Person
from agent_forge.super_agent.super_inbox import inbox_view
from tests.unit.test_person_queue import _ledger_with_three_owners

if TYPE_CHECKING:
    from pathlib import Path

_BEN = Person(id="ben", name="Ben", role="collaborator", ceiling="boundary")
_CAREFUL = Person(id="eve", name="Eve", role="collaborator", ceiling="review")
_CY = Person(id="cy", name="Cy", role="viewer")


@pytest.mark.parametrize(
    ("person", "kind", "expected"),
    [
        (None, "approval", True),
        (_BEN, "approval", True),
        (_BEN, "budget", True),
        (_CAREFUL, "approval", False),
        (_CAREFUL, "budget", False),
        (_CAREFUL, "a_kind_added_later", False),
        (_CAREFUL, "clarification", True),
        (_CAREFUL, "review_bundle", False),
        (_CAREFUL, "conflict", False),
        (_CY, "clarification", False),
        (_CY, "approval", False),
    ],
)
def test_who_may_answer_an_item(person: Person | None, kind: str, expected: bool) -> None:
    assert may_answer(person, kind) is expected


async def test_assigning_replaces_the_owners_and_records_who_did_it(tmp_path: Path) -> None:
    ledger = TicketLedger()
    await _ledger_with_three_owners(ledger, tmp_path)
    lane_item = person_queue(ledger)[0]
    assert lane_item.owners == ("dba-team",)

    assert assign(ledger, lane_item.item.item_id, ["@Ben", "ben", " Dee "], by=_BEN) == (
        "Ben",
        "Dee",
    )
    again = person_queue(ledger)[0]
    assert again.owners == ("Ben", "Dee")
    record = again.tickets[0].metadata[ASSIGNMENT_KEY]
    assert (record["by"], record["role"]) == ("Ben", "collaborator")
    assert record["at"]
    # The lane's owners no longer own it: only the unowned item is left for them.
    assert [e.owners for e in person_queue(ledger, "dba-team")] == [()]

    # No name gives it back to anyone; the owner's change is recorded too.
    assert assign(ledger, lane_item.item.item_id, [], by=None, by_name="akoita") == ()
    assert person_queue(ledger)[0].owners == ()
    assert person_queue(ledger)[0].tickets[0].metadata[ASSIGNMENT_KEY]["by"] == "akoita"


async def test_assigning_is_refused_for_a_viewer_an_unknown_item_and_a_bad_list(
    tmp_path: Path,
) -> None:
    ledger = TicketLedger()
    await _ledger_with_three_owners(ledger, tmp_path)
    item_id = person_queue(ledger)[0].item.item_id

    with pytest.raises(TeamQueueError) as viewer:
        assign(ledger, item_id, ["Cy"], by=_CY)
    assert viewer.value.status_code == 403
    with pytest.raises(TeamQueueError) as missing:
        assign(ledger, "ibx-nope", ["Ben"], by=_BEN)
    assert missing.value.status_code == 404
    with pytest.raises(TeamQueueError):
        assign(ledger, item_id, [f"p{i}" for i in range(11)], by=_BEN)
    # A name is shown in a terminal and in Studio: no control characters, no markup.
    for bad in ("\x1b]0;x\x07owner", "[bold red]akoita[/]", "a/b", "<b>Ben</b>"):
        with pytest.raises(TeamQueueError):
            assign(ledger, item_id, [bad], by=_BEN)
    assert assign(ledger, item_id, ["dba-team", "ben.k_2"], by=_BEN) == ("dba-team", "ben.k_2")


async def test_answering_needs_a_role_and_a_ceiling_that_cover_the_item(tmp_path: Path) -> None:
    ledger = TicketLedger()
    await _ledger_with_three_owners(ledger, tmp_path)
    item_id = person_queue(ledger)[0].item.item_id

    require_may_answer(ledger, item_id, None)
    require_may_answer(ledger, item_id, _BEN)
    for person in (_CAREFUL, _CY):
        with pytest.raises(TeamQueueError) as refused:
            require_may_answer(ledger, item_id, person)
        assert refused.value.status_code == 403


async def test_the_queue_view_knows_a_signed_in_person_without_the_setting(
    tmp_path: Path,
) -> None:
    ledger = TicketLedger()
    await _ledger_with_three_owners(ledger, tmp_path)
    assign(ledger, person_queue(ledger)[0].item.item_id, ["Ben"], by=None)

    token = asking.set(_BEN)
    try:
        as_ben = inbox_view(ledger, [])
    finally:
        asking.reset(token)
    token = asking.set(_CAREFUL)
    try:
        as_eve = inbox_view(ledger, [])
    finally:
        asking.reset(token)

    assert [(i["owners"], i["mine"], i["can_answer"]) for i in as_ben] == [
        (["Ben"], True, True),
        (["@Akoita"], False, True),
        ([], True, True),
    ]
    assert as_ben[0]["assigned_by"] == "owner"
    assert [(i["mine"], i["can_answer"]) for i in as_eve] == [
        (False, False),
        (False, False),
        (True, False),
    ]


def test_the_terminal_lists_the_teams_queue_and_assigns(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    ledger, _ = load_super_ledger(str(repo), ledger_dir=tmp_path / "l", config=ForgeConfig())
    asyncio.run(_ledger_with_three_owners(ledger, repo))
    where = ["--repo", str(repo), "--ledger-dir", str(tmp_path / "l")]
    runner = CliRunner()

    listed = runner.invoke(
        cli_main, ["super", "inbox", *where, "--team", "--output-format", "json"]
    )
    items = json.loads(listed.output)["items"]
    assert len(items) == 3
    done = runner.invoke(cli_main, ["super", "assign", items[2]["item_id"], "ben", *where])
    assert done.exit_code == 0, done.output
    assert "is now for ben" in done.output

    after = runner.invoke(
        cli_main, ["super", "inbox", *where, "--person", "ben", "--output-format", "json"]
    )
    assert [i["owners"] for i in json.loads(after.output)["items"]] == [["ben"]]
    missing = runner.invoke(cli_main, ["super", "assign", "ibx-nope", "ben", *where])
    assert missing.exit_code == 1
