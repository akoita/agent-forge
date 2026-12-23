"""ACP checkpoint handlers against a real checkpoint store (#609).

Drives :class:`SessionCheckpoints` directly: the review diff for added,
deleted, modified and binary files, the disabled and unknown-session answers,
turn results and line marks, and rewind refusals.
"""

from __future__ import annotations

import asyncio
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import ACPSession
from agent_forge.acp import session_checkpoints as sc
from agent_forge.workspace_history.store import CheckpointError, git_available

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(not git_available(), reason="needs git")


class _Wire:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def __call__(self, message: dict[str, Any]) -> None:
        self.sent.append(message)

    @property
    def result(self) -> dict[str, Any]:
        assert "result" in self.sent[-1], self.sent[-1]
        return self.sent[-1]["result"]

    @property
    def error(self) -> str:
        assert "error" in self.sent[-1], self.sent[-1]
        return str(self.sent[-1]["error"]["message"])


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "keep.txt").write_text("one\ntwo\nthree\n")
    (root / "gone.txt").write_text("bye\n")
    (root / "logo.bin").write_bytes(b"\x00\x01\x02")
    return root


@pytest.fixture
def wire() -> _Wire:
    return _Wire()


@pytest.fixture
def checkpoints(wire: _Wire) -> sc.SessionCheckpoints:
    return sc.SessionCheckpoints(wire, enabled=True)


def _session(folder: Path, session_id: str = "s1") -> ACPSession:
    return ACPSession(session_id=session_id, cwd=str(folder))


async def test_diff_lists_added_deleted_modified_and_binary_files(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path
) -> None:
    session = _session(folder)
    await checkpoints.before_turn(session.session_id, session.work_dir, 1, "tidy up")
    (folder / "keep.txt").write_text("one\nTWO\nthree\n")
    (folder / "gone.txt").unlink()
    (folder / "new.txt").write_text("fresh\n")
    (folder / "logo.bin").write_bytes(b"\x00\xff\x02\x03")
    await checkpoints.after_tool(session.session_id, session.work_dir, 1, "write_file", "call-1")

    await checkpoints.handle_diff(7, session)

    result = wire.result
    assert result["enabled"] is True
    assert result["staged"] is False
    assert result["workDir"] == str(folder)
    assert result["worktree"] is None
    assert result["baseId"]
    assert result["turns"] == [{"turn": 1, "prompt": "tidy up"}]
    files = {f["path"]: f for f in result["files"]}
    assert files["keep.txt"]["status"] == "modified"
    assert files["gone.txt"]["status"] == "deleted"
    assert files["new.txt"]["status"] == "added"
    assert files["logo.bin"]["binary"] is True
    assert files["keep.txt"]["binary"] is False
    assert all(f["turn"] == 1 for f in files.values())


async def test_diff_without_changes_is_empty(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path
) -> None:
    session = _session(folder)
    await checkpoints.before_turn(session.session_id, session.work_dir, 1, "look only")

    await checkpoints.handle_diff(1, session)

    assert wire.result["files"] == []


async def test_diff_before_any_checkpoint_has_no_base(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path
) -> None:
    await checkpoints.handle_diff(1, _session(folder))

    assert wire.result["baseId"] is None
    assert wire.result["files"] == []


async def test_diff_when_checkpoints_are_off(wire: _Wire, folder: Path) -> None:
    off = sc.SessionCheckpoints(wire, enabled=False)

    await off.handle_diff(3, _session(folder))

    assert wire.result == {
        "enabled": False,
        "staged": False,
        "baseId": None,
        "files": [],
        "turns": [],
    }


async def test_diff_reports_store_errors(
    checkpoints: sc.SessionCheckpoints,
    wire: _Wire,
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _session(folder)
    store = checkpoints.store_for(session.work_dir)
    assert store is not None

    def broken(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise CheckpointError("store is corrupt")

    monkeypatch.setattr(store, "changes", broken)

    await checkpoints.handle_diff(1, session)

    assert wire.error == "store is corrupt"


@pytest.mark.parametrize(
    "call",
    [
        lambda cp: cp.handle_diff(1, None),
        lambda cp: cp.handle_list(1, None),
        lambda cp: cp.handle_review(1, {"hunks": ["h"]}, None, accept=True),
        lambda cp: cp.handle_attribution(1, {"path": "a"}, None),
        lambda cp: cp.handle_clear_attribution(1, None),
        lambda cp: cp.handle_rewind(1, {}, None, lambda _s: None),
        lambda cp: cp.handle_staged(1, {}, None, lambda _s: None),
    ],
)
async def test_unknown_session_is_an_error_everywhere(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, call: Any
) -> None:
    await call(checkpoints)

    assert wire.error == "Unknown sessionId"


# --- _take and after_tool -----------------------------------------------------


async def test_read_only_tools_take_no_checkpoint(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path
) -> None:
    session = _session(folder)
    await checkpoints.before_turn(session.session_id, session.work_dir, 1, "p")
    (folder / "keep.txt").write_text("changed\n")

    await checkpoints.after_tool(session.session_id, session.work_dir, 1, "read_file", "c1")
    await checkpoints.handle_list(1, session)
    kinds = [c["kind"] for c in wire.result["checkpoints"]]
    assert kinds == ["turn"]

    await checkpoints.after_tool(session.session_id, session.work_dir, 1, "write_file", "c2")
    await checkpoints.after_tool(
        session.session_id, session.work_dir, 1, "write_file", "c3"
    )  # nothing new: skipped
    await checkpoints.handle_list(2, session)
    kinds = [c["kind"] for c in wire.result["checkpoints"]]
    assert kinds == ["edit", "turn"]


async def test_failed_snapshot_is_logged_not_raised(
    checkpoints: sc.SessionCheckpoints, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _session(folder)
    store = checkpoints.store_for(session.work_dir)
    assert store is not None

    def broken(*_a: Any, **_k: Any) -> None:
        raise CheckpointError("disk full")

    monkeypatch.setattr(store, "snapshot", broken)

    assert await checkpoints.take(session.session_id, session.work_dir, turn=1, kind="turn") is None


async def test_store_is_none_without_a_folder(checkpoints: sc.SessionCheckpoints) -> None:
    assert checkpoints.store_for("") is None


# --- turn results and line marks ---------------------------------------------


async def test_attribution_marks_agent_lines_with_the_turn_verification(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path
) -> None:
    session = _session(folder)
    await checkpoints.before_turn(session.session_id, session.work_dir, 1, "fix two")
    (folder / "keep.txt").write_text("one\nTWO\nthree\n")
    await checkpoints.after_tool(session.session_id, session.work_dir, 1, "edit_file", "call-9")
    await checkpoints.after_turn(
        session,
        1,
        "run-1",
        {"verification": {"command": "pytest", "passed": True, "reason": ""}},
    )

    await checkpoints.handle_attribution(1, {"path": "/keep.txt"}, session)

    result = wire.result
    assert result["enabled"] is True
    assert [(r["start"], r["end"], r["turn"]) for r in result["ranges"]] == [(2, 2, 1)]
    assert result["turns"] == [
        {
            "turn": 1,
            "prompt": "fix two",
            "verification": {"command": "pytest", "passed": True, "reason": ""},
        }
    ]

    await checkpoints.handle_clear_attribution(2, session)
    assert wire.result == {"cleared": True}
    await checkpoints.handle_attribution(3, {"path": "keep.txt"}, session)
    assert wire.result["ranges"] == []


async def test_after_turn_without_a_receipt_or_check(
    checkpoints: sc.SessionCheckpoints, folder: Path
) -> None:
    session = _session(folder)
    await checkpoints.before_turn(session.session_id, session.work_dir, 1, "p")
    await checkpoints.after_turn(session, 1, "r", None)
    await checkpoints.after_turn(session, 1, "r", {"verification": "skipped"})

    store = checkpoints.store_for(session.work_dir)
    assert store is not None
    saved = sc._read_json(store.git_dir / sc.TURN_RESULTS_FILE)
    assert saved == {"s1": {"1": {"runId": "r", "verification": None}}}


@pytest.mark.parametrize("path", ["", "../outside.txt", "/"])
async def test_attribution_refuses_paths_outside_the_folder(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path, path: str
) -> None:
    await checkpoints.handle_attribution(1, {"path": path}, _session(folder))

    assert wire.error == "Need a path in the folder"


async def test_attribution_when_checkpoints_are_off(wire: _Wire, folder: Path) -> None:
    off = sc.SessionCheckpoints(wire, enabled=False)

    await off.handle_attribution(1, {"path": "keep.txt"}, _session(folder))
    assert wire.result == {"enabled": False, "ranges": [], "turns": []}

    await off.handle_clear_attribution(2, _session(folder))
    assert wire.result == {"cleared": False}


def test_marks_reset_when_the_user_commits(tmp_path: Path) -> None:
    marks = sc._AttributionMarks(tmp_path / "marks.json")

    assert marks.since("s", "") == 0.0
    assert marks.since("s", "abc") == 0.0  # first head is recorded, not a reset
    assert marks.read()["s"]["head"] == "abc"
    moved = marks.since("s", "def")
    assert moved > 0
    assert marks.since("s", "def") == moved


def test_read_json_tolerates_missing_and_non_object_files(tmp_path: Path) -> None:
    assert sc._read_json(tmp_path / "missing.json") == {}
    (tmp_path / "list.json").write_text("[1, 2]")
    assert sc._read_json(tmp_path / "list.json") == {}


def test_user_head_inside_and_outside_a_repository(tmp_path: Path) -> None:
    assert sc._user_head(str(tmp_path)) == ""
    git = ["git", "-C", str(tmp_path), "-c", "user.email=t@example.com", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], check=True)  # noqa: S603
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)  # noqa: S603
    assert len(sc._user_head(str(tmp_path))) == 40


# --- review and rewind refusals -----------------------------------------------


async def test_review_needs_hunk_ids(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path
) -> None:
    await checkpoints.handle_review(1, {"hunks": "h1"}, _session(folder), accept=True)

    assert wire.error == "Need a list of hunk ids"


async def test_reject_waits_for_the_running_turn(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path
) -> None:
    session = _session(folder)
    session.active_run_task = asyncio.create_task(asyncio.sleep(10))
    try:
        await checkpoints.handle_review(1, {"hunks": ["h1"]}, session, accept=False)
        assert wire.error == "Stop the turn before rejecting changes"
        await checkpoints.handle_rewind(2, {}, session, lambda _s: None)
        assert wire.error == "Stop the turn before rewinding"
    finally:
        session.active_run_task.cancel()


@pytest.mark.parametrize(
    "params",
    [{}, {"checkpointId": "x", "scope": "everything"}, {"scope": "code"}],
)
async def test_rewind_needs_a_checkpoint_and_a_scope(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path, params: dict[str, Any]
) -> None:
    await checkpoints.handle_rewind(1, params, _session(folder), lambda _s: None)

    assert wire.error == "Need a checkpointId and a scope"


async def test_rewind_refuses_another_sessions_checkpoint(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path
) -> None:
    mine, other = _session(folder, "mine"), _session(folder, "other")
    await checkpoints.before_turn(other.session_id, other.work_dir, 1, "theirs")
    await checkpoints.handle_list(1, other)
    their_id = wire.result["checkpoints"][0]["id"]

    await checkpoints.handle_rewind(2, {"checkpointId": their_id, "scope": "code"}, mine, print)

    assert wire.error == "Unknown checkpoint"


async def test_rewind_code_restores_files_and_offers_undo(
    checkpoints: sc.SessionCheckpoints, wire: _Wire, folder: Path
) -> None:
    session = _session(folder)
    await checkpoints.before_turn(session.session_id, session.work_dir, 1, "p")
    await checkpoints.handle_list(1, session)
    first = wire.result["checkpoints"][0]["id"]
    (folder / "keep.txt").write_text("ruined\n")
    (folder / "extra.txt").write_text("x\n")

    await checkpoints.handle_rewind(2, {"checkpointId": first, "scope": "code"}, session, print)

    result = wire.result
    assert result["scope"] == "code"
    assert "keep.txt" in result["restored"]
    assert "extra.txt" in result["deleted"]
    assert result["undoCheckpointId"]
    assert (folder / "keep.txt").read_text() == "one\ntwo\nthree\n"
    assert not (folder / "extra.txt").exists()
