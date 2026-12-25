"""Tests for review swarms: read-only reviewers, refuters, and the report."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.subagent import build_read_only_registry
from agent_forge.orchestration.super_agent import TicketKind, TicketState
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.outside_text import METADATA_KEY
from agent_forge.super_agent.super_swarms import SwarmError, SwarmService
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.super_agent.swarm_review import (
    dedupe_claims,
    fix_instructions,
    parse_claims,
    parse_verdict,
    reviewer_instructions,
)
from agent_forge.tools import create_default_registry
from tests.unit.test_super_swarms import _config, _init_repo

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.super_agent.super_dispatch import DispatchRequest, DispatchResult

_CLAIMS = """I read app.py.

```json
{"claims": [
  {"title": "Division by zero", "file": "app.py", "line": 4, "detail": "div(1, 0) raises."},
  {"title": "Unused import", "file": "app.py", "line": 1, "detail": "os is never used."}
]}
```"""


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
        tmp_path / "user-cfg",
    )
    return _init_repo(tmp_path / "repo")


# -- parsing -------------------------------------------------------------------


def test_parse_claims_reads_the_last_json_block() -> None:
    claims = parse_claims(_CLAIMS, lens="correctness", reviewer="R1")
    assert claims is not None
    assert [c["title"] for c in claims] == ["Division by zero", "Unused import"]
    assert claims[0] == {
        "title": "Division by zero",
        "file": "app.py",
        "line": 4,
        "detail": "div(1, 0) raises.",
        "lens": "correctness",
        "reviewer": "R1",
    }


def test_parse_claims_handles_empty_bare_and_unreadable_replies() -> None:
    assert parse_claims('Nothing wrong.\n{"claims": []}') == []
    assert parse_claims("I could not decide.") is None
    assert parse_claims('```json\n{"claims": [{"file": "x"}, "junk"]}\n```') == []


def test_dedupe_merges_the_same_place_from_two_lenses() -> None:
    a = parse_claims(_CLAIMS, lens="correctness") or []
    b = [{**a[0], "title": "Zero divisor", "lens": "tests"}]
    merged = dedupe_claims([*a, *b])
    assert len(merged) == 2
    assert merged[0]["lenses"] == ["correctness", "tests"]


def test_parse_verdict_defaults_to_keeping_the_claim() -> None:
    assert parse_verdict('```json\n{"verdict": "refuted", "reason": "Guarded."}\n```') == (
        "refuted",
        "Guarded.",
    )
    assert parse_verdict('{"verdict": "holds", "reason": "No guard."}')[0] == "holds"
    assert parse_verdict("Hmm.")[0] == "unclear"


def test_reviewer_and_fix_instructions_name_the_lens_and_the_claims() -> None:
    text = reviewer_instructions("Review the change to app.py.", "security")
    assert "this lens: security" in text
    assert '{"claims": []}' in text
    fix = fix_instructions(
        "Review app.py", [{"title": "Division by zero", "file": "app.py", "line": 4}]
    )
    assert "1. Division by zero (app.py:4)" in fix


# -- reviewers cannot write --------------------------------------------------------


def test_review_members_get_only_read_only_tools() -> None:
    tools = {d.name for d in build_read_only_registry(create_default_registry()).list_definitions()}
    assert tools <= {"read_file", "list_directory", "search_codebase", "git_diff"}
    assert not tools & {"write_file", "edit_file", "run_shell", "git_commit", "git_push"}


# -- runtime -------------------------------------------------------------------


class _Readers:
    """Fake read-only workers: each ticket ends ready, or failed for titles in ``fail``.

    A ready ticket keeps its answer (from ``texts``, by title prefix) in
    ``worker_answer``, as the real read-only dispatcher does.
    """

    def __init__(self, fail: set[str] | None = None) -> None:
        self.fail = fail or set()
        #: Title prefixes of the workers that read outside text while they run.
        self.reads: set[str] = set()
        self.kinds: dict[str, str] = {}
        self.texts: dict[str, str] = {}

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        ledger, _ = load_super_ledger(request.root)
        ticket = next(
            t
            for t in ledger.list_tickets(parent_input_id=request.parent_input_id)
            if t.state == TicketState.ADMITTED
        )
        tid = ticket.ticket_id
        self.kinds[ticket.title] = ticket.kind.value
        ledger.transition_ticket(tid, TicketState.DISPATCHED, attempts=1)
        if any(ticket.title.startswith(f) for f in self.fail):
            ledger.transition_ticket(tid, TicketState.FAILED, blocked_reason="model error")
            return {"ready_for_review": [], "integrated": [], "blocked": [], "failed": [tid]}
        ledger.transition_ticket(tid, TicketState.VERIFYING)
        answer = next((t for p, t in self.texts.items() if ticket.title.startswith(p)), "")
        update: dict[str, Any] = {"worker_answer": answer}
        if any(ticket.title.startswith(r) for r in self.reads):
            update[METADATA_KEY] = True
        ledger.transition_ticket(tid, TicketState.READY_FOR_REVIEW, metadata_update=update)
        return {"ready_for_review": [tid], "integrated": [], "blocked": [], "failed": []}


def _services(
    workers: _Readers, texts: dict[str, str], **cfg: Any
) -> tuple[ThreadService, SwarmService]:
    config = _config(**cfg)
    threads = ThreadService(dispatch_fn=workers, config_loader=lambda: config)
    swarms = SwarmService(
        threads, config_loader=lambda: config, poll_seconds=0.01, judge_policy=lambda _c: None
    )
    workers.texts = texts
    return threads, swarms


async def _review(
    swarms: SwarmService, repo: Path, lenses: list[str], *, refute: bool = True
) -> dict[str, Any]:
    members = [{"title": f"{lens} review", "instructions": "-", "lens": lens} for lens in lenses]
    sid = swarms.create(
        repo, title="Review", goal="Review app.py", pattern="review", members=members, refute=refute
    )["id"]
    await swarms.approve(repo, sid)
    return await swarms.wait(repo, sid, timeout_seconds=10)


def test_refuted_claims_are_dropped_and_the_rest_reported(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Readers()
        texts = {
            "correctness review": _CLAIMS,
            "Check 1": '{"verdict": "holds", "reason": "div has no zero check."}',
            "Check 2": '{"verdict": "refuted", "reason": "os is used on line 9."}',
        }
        _threads, swarms = _services(workers, texts)
        item = await _review(swarms, repo, ["correctness"])
        assert item["state"] == "ready", item["detail"]
        assert item["detail"] == "1 of 2 claims hold; 1 refuted."
        claims = {c["title"]: c for c in item["report"]["claims"]}
        assert claims["Division by zero"]["verdict"] == "holds"
        assert claims["Unused import"]["verdict"] == "refuted"
        assert claims["Unused import"]["reason"] == "os is used on line 9."
        assert item["report"]["kept"] == 1
        # Reviewers and refuters all ran as read-only review tickets.
        assert set(workers.kinds.values()) == {TicketKind.REVIEW.value}
        assert {m["title"] for m in item["members"]} == {
            "correctness review",
            "Check 1: Division by zero",
            "Check 2: Unused import",
        }

    asyncio.run(scenario())


def test_without_refutation_every_claim_is_reported_unchecked(repo: Path) -> None:
    async def scenario() -> None:
        _threads, swarms = _services(_Readers(), {"correctness review": _CLAIMS})
        item = await _review(swarms, repo, ["correctness"], refute=False)
        assert item["state"] == "ready"
        assert [c["verdict"] for c in item["report"]["claims"]] == ["unchecked", "unchecked"]
        assert len(item["members"]) == 1

    asyncio.run(scenario())


def test_claims_over_the_limit_are_reported_unchecked(repo: Path) -> None:
    async def scenario() -> None:
        texts = {"correctness review": _CLAIMS, "Check": '{"verdict": "holds", "reason": "x"}'}
        _threads, swarms = _services(_Readers(), texts, swarm_review_max_claims=1)
        item = await _review(swarms, repo, ["correctness"])
        assert [c["verdict"] for c in item["report"]["claims"]] == ["holds", "unchecked"]

    asyncio.run(scenario())


def test_a_failed_reviewer_or_checker_keeps_what_it_can(repo: Path) -> None:
    async def scenario() -> None:
        texts = {"correctness review": _CLAIMS, "Check 2": '{"verdict": "refuted", "reason": "x"}'}
        _threads, swarms = _services(_Readers(fail={"tests review", "Check 1"}), texts)
        item = await _review(swarms, repo, ["correctness", "tests"])
        assert item["state"] == "ready"
        statuses = {r["title"]: r["status"] for r in item["report"]["reviewers"]}
        assert statuses == {"correctness review": "ok", "tests review": "failed"}
        first = item["report"]["claims"][0]
        assert (first["verdict"], first["reason"]) == ("unclear", "The checker did not finish.")

    asyncio.run(scenario())


def test_review_fails_when_no_reviewer_gives_readable_claims(repo: Path) -> None:
    async def scenario() -> None:
        _threads, swarms = _services(_Readers(), {"correctness review": "I looked around."})
        item = await _review(swarms, repo, ["correctness"])
        assert item["state"] == "failed"
        assert "readable list of claims" in item["detail"]

    asyncio.run(scenario())


def test_report_becomes_one_fix_thread(repo: Path) -> None:
    async def scenario() -> None:
        texts = {"correctness review": _CLAIMS, "Check": '{"verdict": "holds", "reason": "ok"}'}
        threads, swarms = _services(_Readers(), texts)
        item = await _review(swarms, repo, ["correctness"])
        done = await swarms.start_fix_thread(repo, item["id"])
        assert done["state"] == "integrated"
        assert done["detail"] == "Started a fix thread for 2 claims."
        fix = threads.detail(repo, done["selection"]["thread_id"])
        assert fix["title"] == "Fix: Review"
        with pytest.raises(SwarmError):
            await swarms.start_fix_thread(repo, item["id"])

    asyncio.run(scenario())


@pytest.mark.parametrize("member_reads", [True, False])
def test_threads_started_from_a_marked_members_report_are_marked(
    repo: Path, member_reads: bool
) -> None:
    async def scenario() -> None:
        workers = _Readers()
        workers.reads = {"correctness"} if member_reads else set()
        texts = {"correctness review": _CLAIMS, "Check": '{"verdict": "holds", "reason": "ok"}'}
        threads, swarms = _services(workers, texts)
        item = await _review(swarms, repo, ["correctness"])
        done = await swarms.start_fix_thread(repo, item["id"])

        ledger = threads.ledger(repo)
        started = [m["thread_id"] for m in item["members"] if m["title"].startswith("Check")]
        started.append(done["selection"]["thread_id"])
        assert len(started) == 3
        marks = [bool(ledger.get_ticket(tid).metadata.get(METADATA_KEY)) for tid in started]
        assert marks == [member_reads] * 3

    asyncio.run(scenario())


def test_supervisor_runs_a_review_and_turns_it_into_a_fix_thread(repo: Path) -> None:
    from agent_forge.super_agent.supervisor import NullSandbox, create_supervisor_registry

    async def scenario() -> None:
        texts = {
            "Correctness review": _CLAIMS,
            "Check 1": '{"verdict": "holds", "reason": "No zero check."}',
            "Check 2": '{"verdict": "refuted", "reason": "os is used."}',
        }
        threads, swarms = _services(_Readers(), texts)
        tools = create_supervisor_registry(threads, repo, swarms=swarms)
        box = NullSandbox()
        started = await tools.get("start_swarm").execute(
            {
                "title": "Review app",
                "goal": "Review the change to app.py",
                "pattern": "review",
                "instructions": "Review app.py.",
            },
            box,
        )
        assert started.error is None, started.error
        sid = swarms.list_swarms(repo)[0]["id"]
        digest = await tools.get("wait_for_swarm").execute(
            {"swarm_id": sid, "timeout_seconds": 10}, box
        )
        assert "Claims that hold or were not checked (1):" in digest.output
        assert "- [holds] Division by zero (app.py:4)" in digest.output
        assert "- Unused import: os is used." in digest.output
        fixed = await tools.get("integrate_swarm").execute({"swarm_id": sid}, box)
        assert fixed.error is None, fixed.error
        assert "Started fix thread" in fixed.output

    asyncio.run(scenario())
