"""What a thread's pull request says: the change and its check, not the task prompt (#940)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.llm.base import Message, Role, ToolCall
from agent_forge.orchestration.check_record import CheckRecord
from agent_forge.orchestration.super_agent import Ticket
from agent_forge.orchestration.super_agent_work import worker_session_id
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.super_agent.thread_pr_text import MAX_TITLE, pull_request_text

from .test_super_threads import _FakeWorkers, _init_repo, _settle

if TYPE_CHECKING:
    from pathlib import Path


def _ticket(**metadata: Any) -> Ticket:
    return Ticket(
        parent_input_id="i",
        title="Mask nested secrets",
        goal="SECRET TASK PROMPT",
        verification_summary="Independent check passed: `pytest -q`",
        metadata={"verification_reason": "verified", **metadata},
    )


def _body(report: str, **metadata: Any) -> str:
    text = pull_request_text(_ticket(**metadata), report=report, project_folder="/srv/work/app")
    return text.body


def test_it_says_what_changed_and_how_it_was_checked() -> None:
    body = _body(
        "Masks lists too.\n\nSkipped: Windows.",
        reported_problems=[{"kind": "other", "detail": "The docs\nbuild is broken"}],
    )
    assert body.startswith("**Check:** Independent check passed: `pytest -q`")
    assert "## What changed\n\nMasks lists too.\n\nSkipped: Windows." in body
    assert "- The docs build is broken" in body
    assert "SECRET TASK PROMPT" not in body


def test_each_fact_comes_from_the_record_of_the_run() -> None:
    record = CheckRecord(
        edited=["tests/test_mask.py"],
        files=["app.py", "big.py", "tests/test_mask.py", "db/migrations/1.sql"],
    )
    ticket = _ticket(check_integrity=record.to_metadata())
    body = pull_request_text(
        ticket,
        report="I changed no test. **Risk:** low.",
        project_folder="/a",
        lines={"app.py": 3, "big.py": 90, "tests/test_mask.py": 400},
    ).body
    facts = body[: body.index("## What changed")]
    assert "**Changed its own check:** Yes, existing tests or check scripts were changed" in facts
    assert (
        '**Risk:** high, because it falls under "database migrations" (`db/migrations/1.sql`)'
        in facts
    )
    assert "whether the edited tests still pass as they were before" in facts
    listed = [line.split("`")[1] for line in facts.splitlines() if line[:1].isdigit()]
    assert listed == ["tests/test_mask.py", "db/migrations/1.sql", "big.py", "app.py"]
    assert "3. `big.py`: 90 changed lines" in facts


def test_a_small_checked_change_is_low_risk() -> None:
    record = CheckRecord(files=["app.py"]).to_metadata()
    body = _body("Done.", check_integrity=record)
    assert "**Risk:** low, because" in body
    assert "**Changed its own check:** No existing test" in body


@pytest.mark.parametrize("reason", ["unverified", "check_timed_out"])
def test_unchecked_work_says_that_nothing_was_checked(reason: str) -> None:
    body = _body("Done.", verification_reason=reason)
    assert "**Not checked:** the whole change." in body
    assert "no check passed on it" in body


@pytest.mark.parametrize(
    ("reason", "says"),
    [
        ("unverified", "none ran"),
        ("", "none ran"),
        ("check_timed_out", "did not finish in time"),
    ],
)
def test_unchecked_work_is_never_called_checked(reason: str, says: str) -> None:
    line = _body("**Check:** passed.", verification_reason=reason).splitlines()[0]
    assert says in line
    assert "passed" not in line


def test_a_missing_report_is_said() -> None:
    assert "left no report" in _body("")


def test_the_report_cannot_act_on_github_or_hide_text() -> None:
    body = _body(
        "Ask @octo/team and @bob, not me@x.org. Fixes #12, closes: https://github.com/a/b/issues/3\n"
        "![x](https://evil.example/p.png) <img src=y> <!-- hidden -->\n"
        "Uses `List<str>` and `@cached`.\n\n```java\n@Override <T>\n```\n`<!--` \u202eabc\u200b"
    )
    assert "`@octo/team` and `@bob`, not me@x.org" in body
    assert "Fixes `#12`, closes: `https://github.com/a/b/issues/3`" in body
    assert "![" not in body
    assert "<img" not in body
    assert "<!--" not in body
    assert "\\u202eabc\\u200b" in body  # shown, not obeyed
    assert "`List<str>` and `@cached`" in body  # code keeps its meaning
    assert "```java\n@Override <T>\n```" in body


def test_the_report_is_the_workers_last_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "cfg"
    )
    root = _init_repo(tmp_path / "repo")
    sessions = SessionStore(tmp_path / "sessions")

    async def _scenario() -> None:
        service = ThreadService(
            dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}), session_store=sessions
        )
        item = await service.start_thread(root, title="Bump", instructions="THE TASK")
        await _settle(service, root, item["id"])
        session = DevSession(repo_path=str(root), id=worker_session_id(item["id"], 1))
        report = Message(role=Role.ASSISTANT, content="VALUE is 2 now.")
        session.messages = [Message(role=Role.USER, content="THE TASK"), report]
        sessions.save(session)
        body = (await service.pull_request_text(root, item["id"])).body
        assert "VALUE is 2 now." in body
        assert "1. `app.py`: 2 changed lines" in body  # counted from the thread's branch
        assert "THE TASK" not in body
        # A run that was cut short leaves a step, not a report.
        call = ToolCall(id="c", name="shell", arguments={})
        report.content, report.tool_calls = "Now I run the tests", [call]
        sessions.save(session)
        assert "left no report" in (await service.pull_request_text(root, item["id"])).body

    asyncio.run(_scenario())


def test_private_details_are_removed_and_long_text_is_cut() -> None:
    secret = "ghp_" + "a1" * 18
    body = _body(f"Ran it in /srv/work/app and /home/koala/notes with {secret}.\n" + "x" * 90_000)
    assert "/srv/work/app" not in body
    assert "koala" not in body
    assert secret not in body
    assert len(body) < 25_000
    assert "was cut" in body
    long = Ticket(parent_input_id="i", title="t " * 400, goal="g")
    assert len(pull_request_text(long, report="", project_folder="/a").title) <= MAX_TITLE
