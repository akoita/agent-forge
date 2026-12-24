"""One queue per person over the Super-Agent inbox (#842)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from click.testing import CliRunner

from agent_forge.cli import main as cli_main
from agent_forge.config import ForgeConfig
from agent_forge.orchestration.lanes import LanePolicy
from agent_forge.orchestration.person_queue import current_person, person_queue
from agent_forge.orchestration.super_agent import (
    AdmissionPolicy,
    AttentionBudget,
    SuperAgentRouter,
    TicketDraft,
    TicketLedger,
)
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.super_agent.super_inbox import inbox_view

if TYPE_CHECKING:
    from pathlib import Path

LANES = """
default_lane = "asks-first"

[lanes.asks-first]
admission = "strict"
landing = "person"

[[rules]]
lane = "always-human"
paths = ["db/**"]
owners = ["dba-team"]
"""


def _planner(*drafts: TicketDraft) -> Any:
    async def _plan(*_args: Any) -> list[TicketDraft]:
        return list(drafts)

    return _plan


async def _ledger_with_three_owners(ledger: TicketLedger, repo: Path) -> None:
    """One item owned by a lane rule, one by the issue's assignee, one by nobody."""
    router = SuperAgentRouter(
        repo_path=repo,
        ledger=ledger,
        admission=AdmissionPolicy(mode="strict"),
        attention_budget=AttentionBudget(max_active_interrupts=10, max_interrupts_per_window=10),
        lanes=LanePolicy.from_toml(LANES),
        planner_fn=_planner(
            TicketDraft(title="Migrate", goal="Add a column", scope_globs=["db/m/3.py"])
        ),
    )
    await router.route_input("migrate", idempotency_key="a")
    router._planner_fn = _planner(TicketDraft(title="Fix", goal="Fix it", scope_globs=["a.py"]))
    await router.route_input("fix", idempotency_key="b", metadata={"owners": ["@Akoita"]})
    router._planner_fn = _planner(TicketDraft(title="Tidy", goal="Tidy", scope_globs=["b.py"]))
    await router.route_input("tidy", idempotency_key="c")


class TestPersonQueue:
    async def test_each_person_sees_their_items_and_unowned_ones(self, tmp_path: Path) -> None:
        ledger = TicketLedger()
        await _ledger_with_three_owners(ledger, tmp_path)

        everyone = person_queue(ledger)
        mine = person_queue(ledger, "akoita")
        dba = person_queue(ledger, "DBA-team")

        assert [e.owners for e in everyone] == [("dba-team",), ("@Akoita",), ()]
        assert {e.group for e in everyone} == {"approval"}
        assert [e.tickets[0].title for e in mine] == ["Fix", "Tidy"]
        assert [e.tickets[0].title for e in dba] == ["Migrate", "Tidy"]

    async def test_an_answered_item_leaves_the_queue(self, tmp_path: Path) -> None:
        ledger = TicketLedger()
        await _ledger_with_three_owners(ledger, tmp_path)
        first = person_queue(ledger, "akoita")[0]

        AttentionBudget().resolve_item(ledger, first.item.item_id, "approve")

        assert [e.tickets[0].title for e in person_queue(ledger, "akoita")] == ["Tidy"]

    def test_person_comes_from_config(self) -> None:
        cfg = ForgeConfig()
        assert current_person(cfg) == ""
        cfg.super_agent.person = " akoita "
        assert current_person(cfg) == "akoita"


class TestStudioView:
    async def test_items_carry_group_owners_and_mine(self, tmp_path: Path) -> None:
        ledger = TicketLedger()
        await _ledger_with_three_owners(ledger, tmp_path)

        view = inbox_view(ledger, [], person="akoita")
        anonymous = inbox_view(ledger, [], person="")

        assert [(i["owners"], i["mine"], i["group"]) for i in view] == [
            (["dba-team"], False, "approval"),
            (["@Akoita"], True, "approval"),
            ([], True, "approval"),
        ]
        assert {i["mine"] for i in anonymous} == {None}


class TestTerminal:
    def test_inbox_shows_the_persons_queue(self, tmp_path: Path) -> None:
        import asyncio

        repo = tmp_path / "repo"
        repo.mkdir()
        cfg = ForgeConfig()
        ledger, _ = load_super_ledger(str(repo), ledger_dir=tmp_path / "l", config=cfg)
        asyncio.run(_ledger_with_three_owners(ledger, repo))
        args = ["super", "inbox", "--repo", str(repo), "--ledger-dir", str(tmp_path / "l")]

        mine = CliRunner().invoke(
            cli_main, [*args, "--person", "akoita", "--output-format", "json"]
        )
        everyone = CliRunner().invoke(cli_main, [*args, "--everyone", "--output-format", "json"])
        text = CliRunner().invoke(cli_main, [*args, "--person", "dba-team"])

        assert mine.exit_code == 0, mine.output
        data = json.loads(mine.output)
        assert data["person"] == "akoita"
        assert [i["owners"] for i in data["items"]] == [["@Akoita"], []]
        assert len(json.loads(everyone.output)["items"]) == 3
        assert "Waiting on dba-team" in text.output
        assert "anyone" in text.output
