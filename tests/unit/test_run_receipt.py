"""The receipt of a recorded run, in ``agent-forge status`` and terminal chat."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from agent_forge.agent import persistence
from agent_forge.agent.chat_cost import receipt_report
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.receipt import receipt_markdown, run_receipt
from agent_forge.agent.session import DevSession, SessionTurn
from agent_forge.cli import main
from agent_forge.config import ForgeConfig

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(persistence, "_default_runs_dir", lambda: tmp_path)
    journal = RunJournal("run-1")
    journal.append(
        "action_result",
        {
            "tool_name": "edit_file",
            "arguments": {},
            "result": {
                "exit_code": 0,
                "metadata": {
                    "diff": {"path": "/workspace/a|b.py", "old_text": "x\n", "new_text": "y\n"}
                },
            },
        },
    )
    journal.append(
        "action_result",
        {
            "tool_name": "run_shell",
            "arguments": {"command": "echo `date`\nfalse"},
            "result": {"exit_code": 1},
            "duration_ms": 1500,
        },
    )
    journal.append(
        "verification_recorded", {"command": "make check", "passed": True, "exit_code": 0}
    )
    return "run-1"


def test_markdown_lists_changes_commands_and_the_check(recorded: str) -> None:
    receipt = run_receipt(recorded)
    assert receipt is not None
    text = receipt_markdown(receipt)
    assert "| `a\\|b.py` | +1 | -1 |" in text
    assert "- `echo 'date' false`: exit 1, 1.5 s" in text
    assert "- `make check`: passed" in text
    assert "2 tool calls" in text
    assert "Files changed by a command are not listed." in text


def test_status_prints_the_receipt(recorded: str) -> None:
    shown = CliRunner().invoke(main, ["status", recorded, "--receipt"])
    assert shown.exit_code == 0, shown.output
    assert "## Verification" in shown.output
    as_json = CliRunner().invoke(main, ["status", recorded, "--receipt", "--output-format", "json"])
    assert json.loads(as_json.stdout)["verification"]["passed"] is True


def test_status_receipt_of_an_unknown_run_fails(recorded: str) -> None:
    del recorded
    shown = CliRunner().invoke(main, ["status", "nope", "--receipt"])
    assert shown.exit_code == 1


def test_chat_shows_the_receipt_of_a_turn(recorded: str, tmp_path: Path) -> None:
    session = DevSession(repo_path=str(tmp_path))
    cfg = ForgeConfig()
    assert receipt_report(session, cfg, []) == "No turns yet."
    session.turns = [
        SessionTurn(turn_index=0, prompt="a", run_id=recorded),
        SessionTurn(turn_index=1, prompt="b", run_id="lost"),
    ]
    assert "`make check`: passed" in receipt_report(session, cfg, ["1"])
    assert "Turn 2 has no record" in receipt_report(session, cfg, [])
    for wrong in (["3"], ["0"], ["x"], ["1", "2"]):
        assert receipt_report(session, cfg, wrong).startswith("Usage: /receipt")
