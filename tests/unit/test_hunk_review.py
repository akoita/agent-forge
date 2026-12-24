"""Per-hunk review of the agent's changes in live mode (ADR-034, #340)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.workspace_history.hunks import file_hunks, merge
from agent_forge.workspace_history.store import CheckpointStore, git_available

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(not git_available(), reason="git is not installed")

BASE = b"".join(f"line {n}\r\n".encode() for n in range(1, 21))


def _edited() -> bytes:
    lines = BASE.splitlines(keepends=True)
    lines[1] = b"line two, by the agent\r\n"
    lines[17] = b"line eighteen, by the agent\n"
    return b"".join(lines)


def _files(changes: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["path"]: f for f in changes["files"]}


@pytest.fixture
def started(tmp_path: Path) -> tuple[Path, CheckpointStore]:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.txt").write_bytes(BASE)
    (ws / "gone.txt").write_text("remove me\n")
    store = CheckpointStore(ws, tmp_path / "store")
    store.snapshot("s1", turn=1, kind="turn", label="tidy the app")
    return ws, store


class TestHunks:
    def test_merge_keeps_bytes_outside_the_chosen_hunks(self) -> None:
        new = _edited()
        first, second = file_hunks("app.txt", BASE, new)
        merged, matched = merge("app.txt", BASE, new, {second.id})
        assert matched == {second.id}
        assert merged == BASE.replace(b"line 18\r\n", b"line eighteen, by the agent\n")
        assert merge("app.txt", BASE, new, {first.id, second.id})[0] == new
        assert merge("app.txt", BASE, new, set())[0] == BASE


class TestLiveReview:
    def test_rejecting_one_hunk_keeps_the_others(
        self, started: tuple[Path, CheckpointStore]
    ) -> None:
        ws, store = started
        store.snapshot("s1", turn=1, kind="edit", tool_call_id="call-1", only_if_changed=True)
        (ws / "app.txt").write_bytes(_edited())
        store.snapshot("s1", turn=1, kind="edit", tool_call_id="call-2", only_if_changed=True)

        changes = store.changes("s1")
        app = _files(changes)["app.txt"]
        assert app["turn"] == 1 and app["status"] == "modified"
        assert changes["turns"] == [{"turn": 1, "prompt": "tidy the app"}]
        first, second = app["hunks"]
        assert (first["oldStart"], first["newStart"]) == (2, 2)
        assert [line["kind"] for line in first["lines"]] == [" ", "-", "+", " ", " ", " "]

        result = store.review("s1", [first["id"]], accept=False)
        assert result == {"applied": [first["id"]], "stale": []}
        assert (ws / "app.txt").read_bytes() == BASE.replace(
            b"line 18\r\n", b"line eighteen, by the agent\n"
        )
        remaining = _files(store.changes("s1"))["app.txt"]["hunks"]
        assert [h["id"] for h in remaining] == [second["id"]]

    def test_accepting_moves_the_review_base_and_keeps_the_folder(
        self, started: tuple[Path, CheckpointStore]
    ) -> None:
        ws, store = started
        (ws / "app.txt").write_bytes(_edited())
        first, second = _files(store.changes("s1"))["app.txt"]["hunks"]

        assert store.review("s1", [second["id"]], accept=True)["applied"] == [second["id"]]
        assert (ws / "app.txt").read_bytes() == _edited()
        left = _files(store.changes("s1"))["app.txt"]["hunks"]
        assert [h["id"] for h in left] == [first["id"]]

        # Rejecting what is left goes back to the accepted state, not the start.
        store.review("s1", [first["id"]], accept=False)
        assert (ws / "app.txt").read_bytes() == BASE.replace(
            b"line 18\r\n", b"line eighteen, by the agent\n"
        )
        assert store.changes("s1")["files"] == []

    def test_added_deleted_and_binary_files_are_whole_hunks(
        self, started: tuple[Path, CheckpointStore]
    ) -> None:
        ws, store = started
        (ws / "gone.txt").unlink()
        (ws / "pkg").mkdir()
        (ws / "pkg" / "new.py").write_text("x = 1\n")
        (ws / "logo.bin").write_bytes(b"\x00\x01\x02")
        files = _files(store.changes("s1"))
        assert {p: f["status"] for p, f in files.items()} == {
            "gone.txt": "deleted",
            "logo.bin": "added",
            "pkg/new.py": "added",
        }
        assert files["logo.bin"]["binary"] is True
        assert [line["text"] for line in files["pkg/new.py"]["hunks"][0]["lines"]] == ["x = 1"]

        ids = [f["hunks"][0]["id"] for f in files.values()]
        assert sorted(store.review("s1", ids, accept=False)["applied"]) == sorted(ids)
        assert (ws / "gone.txt").read_text() == "remove me\n"
        assert not (ws / "pkg").exists()
        assert not (ws / "logo.bin").exists()

    def test_a_hunk_that_changed_since_listing_is_stale(
        self, started: tuple[Path, CheckpointStore]
    ) -> None:
        ws, store = started
        (ws / "app.txt").write_bytes(_edited())
        first, _ = _files(store.changes("s1"))["app.txt"]["hunks"]
        (ws / "app.txt").write_bytes(_edited().replace(b"line two", b"line 2!"))
        result = store.review("s1", [first["id"]], accept=False)
        assert result == {"applied": [], "stale": [first["id"]]}
        assert b"line 2!" in (ws / "app.txt").read_bytes()
