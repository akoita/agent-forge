"""Credentials are masked in a thread's failure texts before they are kept."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_forge.orchestration.super_agent import Ticket, TicketLedger, TicketState
from agent_forge.private_text import without_secrets
from agent_forge.super_agent.super_thread_state import _ThreadRuntime

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

MASK = "***REDACTED***"
ADDRESS = "https://deploy:hunter2-pass@packages.example.test/simple"


def test_the_sign_in_part_of_an_address_is_masked() -> None:
    text = without_secrets(f"Could not fetch {ADDRESS}: 401")

    assert "hunter2-pass" not in text
    assert "deploy" not in text
    assert f"https://{MASK}@packages.example.test/simple: 401" in text


def test_a_token_alone_in_an_address_is_masked() -> None:
    assert without_secrets("git clone https://abc123tok@host.test/r.git") == (
        f"git clone https://{MASK}@host.test/r.git"
    )


def test_text_shaped_like_a_key_is_masked() -> None:
    key = "sk-" + "a1B2" * 8

    assert without_secrets(f"401 for key {key}.") == f"401 for key {MASK}."


def test_a_credential_of_the_environment_is_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REGISTRY_PASSWORD", "correct-horse-battery")
    monkeypatch.setenv("SHORT_TOKEN", "abc")

    text = without_secrets("login failed with correct-horse-battery, abc was not used")

    assert text == f"login failed with {MASK}, abc was not used"


def test_ordinary_text_and_addresses_are_kept() -> None:
    text = "Setup failed (exit 1): see https://example.test/docs and mail me@example.test"

    assert without_secrets(text) == text
    assert without_secrets("") == ""


def test_masking_twice_changes_nothing() -> None:
    once = without_secrets(f"{ADDRESS} sk-" + "a1B2" * 8)

    assert without_secrets(once) == once


def _ledger_with_ticket(tmp_path: Path) -> tuple[TicketLedger, str]:
    ledger = TicketLedger(tmp_path / "ledger")
    ticket = ledger.add_ticket(Ticket(parent_input_id="inp-1", title="Fix it", goal="Fix it"))
    for state in (TicketState.TRIAGED, TicketState.ADMITTED, TicketState.DISPATCHED):
        ledger.transition_ticket(ticket.ticket_id, state)
    return ledger, ticket.ticket_id


def test_a_failure_reason_is_masked_before_the_ledger_keeps_it(tmp_path: Path) -> None:
    ledger, ticket_id = _ledger_with_ticket(tmp_path)

    failed = ledger.transition_ticket(
        ticket_id, TicketState.FAILED, blocked_reason=f"Setup failed: {ADDRESS} refused"
    )

    assert "hunter2-pass" not in failed.blocked_reason
    assert "packages.example.test" in failed.blocked_reason
    for kept in (tmp_path / "ledger").iterdir():
        assert "hunter2-pass" not in kept.read_text()
    reloaded = TicketLedger.recover(tmp_path / "ledger").get_ticket(ticket_id)
    assert reloaded.blocked_reason == failed.blocked_reason


def test_a_failed_check_keeps_one_reason_in_both_places(tmp_path: Path) -> None:
    ledger, ticket_id = _ledger_with_ticket(tmp_path)
    reason = f"Check failed: {ADDRESS}"

    ledger.transition_ticket(ticket_id, TicketState.VERIFYING)
    blocked = ledger.transition_ticket(
        ticket_id,
        TicketState.BLOCKED_ON_HUMAN,
        blocked_reason=reason,
        verification_summary=reason,
        metadata_update={"check_failed": reason, "check_output": reason, "branch_note": ADDRESS},
    )
    later = ledger.update_ticket_metadata(ticket_id, {"check_output": reason})

    assert blocked.metadata["check_failed"] == blocked.blocked_reason
    for text in (blocked.blocked_reason, blocked.verification_summary):
        assert "hunter2-pass" not in text
    assert "hunter2-pass" not in later.metadata["check_output"]
    # Other metadata is not text from a command, and is kept as written.
    assert blocked.metadata["branch_note"] == ADDRESS


def test_a_thread_shows_its_errors_masked() -> None:
    rt = _ThreadRuntime()

    rt.add("error", f"Could not start: {ADDRESS}")
    rt.add("step", "Reading files")

    assert "hunter2-pass" not in rt.activity[0].text
    assert rt.activity[1].text == "Reading files"
