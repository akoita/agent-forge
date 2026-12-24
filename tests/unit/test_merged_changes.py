"""Changes count once they reach the main branch, however they got there (#908)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from agent_forge.acp.server import ACPServer
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.agent.session import DevSession, SessionStore, SessionTurn
from agent_forge.cli import main as cli
from agent_forge.config import ForgeConfig
from agent_forge.merged_changes import merged_changes
from agent_forge.orchestration.super_agent import Ticket, TicketState
from agent_forge.orchestration.super_agent_store import keep_ticket_change, load_super_ledger
from agent_forge.workspace_history import CheckpointStore, WorkspaceHistory

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.merged_changes import MergedChanges

BODY = "".join(f"value_{n} = {n}\n" for n in range(10))


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(cwd: Path, message: str) -> str:
    _git(cwd, "add", "-A")
    _git(cwd, "commit", "-qm", message)
    return _git(cwd, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "README.md").write_text("hello\n")
    _commit(root, "start")
    return root


class _Chat:
    """A saved session whose turns write files, with the checkpoints an interface takes."""

    def __init__(self, repo: Path, title: str = "Add values") -> None:
        self.dev = DevSession(repo_path=str(repo), title=title)
        self.store = SessionStore()
        self.history = WorkspaceHistory()

    def turn(self, folder: Path, files: dict[str, str]) -> None:
        number = len(self.dev.turns) + 1

        async def run() -> None:
            await self.history.before_turn(self.dev.id, str(folder), number, "go")
            for name, text in files.items():
                (folder / name).write_text(text)
            await self.history.end_turn(self.dev.id, str(folder), number)

        asyncio.run(run())
        self.dev.turns.append(SessionTurn(turn_index=number - 1, prompt="go", run_id=f"r{number}"))
        self.store.save(self.dev)


def _thread(repo: Path, files: dict[str, str], *, title: str = "Fix it") -> Ticket:
    """A finished thread with its change on its own branch."""
    ledger, _ = load_super_ledger(repo)
    ticket = Ticket(parent_input_id="i", title=title, goal="g", state=TicketState.READY_FOR_REVIEW)
    ticket.branch = f"agent-forge/{ticket.ticket_id}"
    base = _git(repo, "symbolic-ref", "--short", "HEAD")
    _git(repo, "checkout", "-qb", ticket.branch)
    for name, text in files.items():
        (repo / name).write_text(text)
    ticket.metadata["commit_sha"] = _commit(repo, "work")
    _git(repo, "checkout", "-q", base)
    return ledger.add_ticket(ticket)


def _update(repo: Path, ticket: Ticket, **metadata: str) -> None:
    load_super_ledger(repo)[0].update_ticket_metadata(ticket.ticket_id, metadata)


def _titles(found: MergedChanges) -> list[str]:
    return [change.title for change in found.changes]


def test_a_session_counts_once_its_work_is_committed_on_main(repo: Path) -> None:
    chat = _Chat(repo)
    chat.turn(repo, {"a.py": BODY})
    assert merged_changes(repo).changes == []

    commit = _commit(repo, "my own words")
    found = merged_changes(repo)
    assert [(c.kind, c.id, c.title, c.commit) for c in found.changes] == [
        ("session", chat.dev.id, "Add values", commit)
    ]
    assert found.branch == "main"
    assert merged_changes(repo).to_json() == found.to_json()


def test_work_on_another_branch_counts_only_after_a_squash_merge(repo: Path) -> None:
    chat = _Chat(repo)
    _git(repo, "checkout", "-qb", "topic")
    chat.turn(repo, {"a.py": BODY})
    _commit(repo, "wip")
    assert merged_changes(repo).changes == []

    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--squash", "topic")
    _commit(repo, "squashed")
    assert _titles(merged_changes(repo)) == ["Add values"]


def test_turns_that_landed_together_are_one_change(repo: Path) -> None:
    chat = _Chat(repo)
    chat.turn(repo, {"a.py": BODY})
    chat.turn(repo, {"b.py": BODY})
    _commit(repo, "both")
    chat.turn(repo, {"c.py": BODY})
    assert len(merged_changes(repo).changes) == 1
    _commit(repo, "later")
    assert len(merged_changes(repo).changes) == 2


def test_a_touched_up_change_counts_and_a_rewritten_one_does_not(repo: Path) -> None:
    chat = _Chat(repo)
    chat.turn(repo, {"a.py": BODY, "b.py": BODY.replace("value", "other")})
    (repo / "a.py").write_text(BODY.replace("value_1 ", "first "))
    (repo / "b.py").write_text(BODY.replace("value", "other"))
    _commit(repo, "touched up")
    assert len(merged_changes(repo).changes) == 1

    chat.turn(repo, {"c.py": BODY})
    (repo / "c.py").write_text(BODY.replace("value", "mine"))
    _commit(repo, "rewritten")
    assert len(merged_changes(repo).changes) == 1


def test_undone_work_does_not_count(repo: Path) -> None:
    chat = _Chat(repo)
    chat.turn(repo, {"a.py": BODY})
    asyncio.run(chat.history.undo_last_turn(chat.dev, str(repo)))
    chat.store.save(chat.dev)
    (repo / "a.py").write_text(BODY)
    _commit(repo, "typed by hand")
    assert merged_changes(repo).changes == []


def test_a_session_worktree_counts_after_the_worktree_is_gone(repo: Path, tmp_path: Path) -> None:
    chat = _Chat(repo)
    tree = tmp_path / "tree"
    _git(repo, "worktree", "add", "-q", "-b", "session", str(tree))
    chat.turn(tree, {"a.py": BODY})
    _commit(tree, "agent work")
    _git(repo, "merge", "-q", "--no-ff", "-m", "bring it", "session")
    _git(repo, "worktree", "remove", "--force", str(tree))
    assert _titles(merged_changes(repo)) == ["Add values"]


def test_a_counted_session_stays_after_its_checkpoints_and_itself_are_deleted(repo: Path) -> None:
    chat = _Chat(repo)
    chat.turn(repo, {"a.py": BODY})
    _commit(repo, "commit subject")
    merged_changes(repo)
    store = CheckpointStore(repo)
    shutil.rmtree(store.git_dir / "refs")
    assert _titles(merged_changes(repo)) == ["Add values"]
    record = (store.git_dir / "merged-changes.json").read_text()
    assert "Add values" not in record  # the title goes with the session
    shutil.rmtree(chat.store.base_dir / chat.dev.id)
    assert _titles(merged_changes(repo)) == ["commit subject"]


def test_a_change_taken_off_main_no_longer_counts(repo: Path) -> None:
    chat = _Chat(repo)
    chat.turn(repo, {"a.py": BODY})
    _commit(repo, "one")
    assert len(merged_changes(repo).changes) == 1
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    assert merged_changes(repo).changes == []


def test_a_merged_thread_counts_with_the_date_it_reached_main(repo: Path) -> None:
    _git(repo, "checkout", "-qb", "feature")
    ticket = _thread(repo, {"a.py": BODY})
    _git(repo, "merge", "-q", "--no-ff", "-m", "thread", ticket.branch)
    _update(
        repo, ticket, integration_status="merged", merged_revision=_git(repo, "rev-parse", "HEAD")
    )
    assert merged_changes(repo).changes == []  # on the feature branch only

    _git(repo, "checkout", "-q", "main")
    (repo / "x").write_text("x1\n")
    _commit(repo, "unrelated")
    _git(repo, "merge", "-q", "--no-ff", "-m", "feature", "feature")
    found = merged_changes(repo).changes
    assert [(c.kind, c.title, c.commit) for c in found] == [
        ("thread", "Fix it", _git(repo, "rev-parse", "HEAD"))
    ]


def test_a_thread_applied_during_a_chat_turn_is_not_counted_twice(repo: Path) -> None:
    ticket = _thread(repo, {"a.py": BODY})
    assert keep_ticket_change(repo, ticket.ticket_id, ticket.branch)
    _update(repo, ticket, integration_status="applied")
    _Chat(repo).turn(repo, {"a.py": BODY})
    _commit(repo, "applied work")
    assert [c.kind for c in merged_changes(repo).changes] == ["thread"]
    assert [c.kind for c in merged_changes(repo).changes] == ["thread"]


def test_a_thread_nobody_landed_does_not_count_for_similar_lines(repo: Path) -> None:
    _thread(repo, {"a.py": BODY})
    (repo / "a.py").write_text(BODY)
    _commit(repo, "typed by hand")
    assert merged_changes(repo).changes == []


def test_a_merged_pull_request_counts_once_it_is_fetched(repo: Path, tmp_path: Path) -> None:
    host = tmp_path / "host.git"
    _git(repo, "clone", "-q", "--bare", str(repo), str(host))
    _git(repo, "remote", "add", "origin", str(host))
    ticket = _thread(repo, {"a.py": BODY})
    other = tmp_path / "other"
    _git(repo, "clone", "-q", str(host), str(other))
    (other / "a.py").write_text(BODY)
    squashed = _commit(other, "Fix it (#1)")
    _git(other, "push", "-q", "origin", "main")
    _update(repo, ticket, integration_status="pr_merged", merged_revision=squashed, pr_url="u")

    before = merged_changes(repo)
    assert (before.changes, before.not_pulled) == ([], 1)
    _git(repo, "fetch", "-q", "origin")
    after = merged_changes(repo)
    assert ([c.commit for c in after.changes], after.not_pulled) == ([squashed], 0)


def test_an_older_commit_with_the_same_lines_proves_nothing(repo: Path) -> None:
    (repo / "a.py").write_text(BODY)
    _commit(repo, "had it before")
    (repo / "a.py").write_text("")
    _commit(repo, "emptied")
    time.sleep(1.1)
    _Chat(repo).turn(repo, {"a.py": BODY})
    assert merged_changes(repo).changes == []


def test_deleted_and_oddly_named_files_count(repo: Path) -> None:
    (repo / "old file é.py").write_text(BODY)
    _commit(repo, "old")
    chat = _Chat(repo)
    number = chat.dev.turns
    assert number == []

    async def run() -> None:
        await chat.history.before_turn(chat.dev.id, str(repo), 1, "go")
        (repo / "old file é.py").unlink()
        await chat.history.end_turn(chat.dev.id, str(repo), 1)

    asyncio.run(run())
    chat.dev.turns.append(SessionTurn(turn_index=0, prompt="go", run_id="r"))
    chat.store.save(chat.dev)
    _commit(repo, "remove it")
    assert len(merged_changes(repo).changes) == 1


def test_a_project_in_a_subfolder_counts_its_own_sessions(repo: Path) -> None:
    sub = repo / "part"
    sub.mkdir()
    _Chat(sub).turn(sub, {"a.py": BODY})
    _commit(repo, "part")
    assert len(merged_changes(sub).changes) == 1


def test_says_why_nothing_can_be_counted(repo: Path, tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "not a Git repository" in merged_changes(plain).note
    _git(repo, "branch", "-m", "trunk")
    assert "no main branch" in merged_changes(repo).note


def test_a_merged_change_is_counted_before_its_checkpoints_are_deleted(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = _Chat(repo)
    chat.turn(repo, {"a.py": BODY})
    _commit(repo, "nobody looked at the count yet")
    monkeypatch.setattr("agent_forge.workspace_history.store.MAX_AGE_SECONDS", -60)
    later = CheckpointStore(repo)
    later.snapshot("another-session", turn=1, kind="turn")
    assert later.list_checkpoints(chat.dev.id) == []
    assert _titles(merged_changes(repo)) == ["Add values"]


def test_the_terminal_lists_the_changes(repo: Path) -> None:
    empty = CliRunner().invoke(cli, ["merged", "--repo", str(repo)])
    assert "No merged changes yet" in empty.output
    _Chat(repo).turn(repo, {"a.py": BODY})
    commit = _commit(repo, "done")
    listed = CliRunner().invoke(cli, ["merged", "--repo", str(repo)])
    assert listed.exit_code == 0
    assert "1 change made with Agent Forge is on main" in listed.output
    assert f"{commit[:7]}  chat    Add values" in listed.output
    raw = CliRunner().invoke(cli, ["merged", "--repo", str(repo), "--output-format", "json"])
    assert json.loads(raw.output)["changes"][0]["commit"] == commit


def test_studio_reads_the_same_count_after_sign_in(repo: Path) -> None:
    _Chat(repo).turn(repo, {"a.py": BODY})
    _commit(repo, "done")
    app = create_acp_ws_app(
        workspace_root=repo,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token="t" * 32,
        sandbox_idle_timeout_seconds=None,
        config_loader=ForgeConfig,
    )
    with TestClient(app) as client:
        assert client.get("/workspace/merged-changes").status_code == 401
        client.post("/auth/session", headers={"Authorization": "Bearer " + "t" * 32})
        answer = client.get("/workspace/merged-changes")
    assert answer.json() == merged_changes(repo).to_json()
    assert answer.json()["count"] == 1
