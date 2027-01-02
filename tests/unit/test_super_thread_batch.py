"""Applying every finished thread at once: combine, check, write, resolve clashes, undo."""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from waiting import polling

from agent_forge.acp import ACPServer
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.orchestration.super_agent import TicketState
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.orchestration.super_agent_work import TicketVerificationResult
from agent_forge.super_agent import shadow_repo
from agent_forge.super_agent.super_threads import ThreadError, ThreadService
from agent_forge.super_agent.supervisor import create_supervisor_registry
from agent_forge.super_agent.thread_batch import (
    FilesChangedError,
    ThreadChange,
    plan_batch,
    write_plan,
)
from tests.unit.test_super_threads import _git, _init_repo

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_forge.super_agent.super_dispatch import DispatchRequest, DispatchResult

_LINES = [f"line{i}\n" for i in range(20)]


def _text(**changed: str) -> str:
    """The base file with some lines replaced, such as ``l3="three"``."""
    lines = list(_LINES)
    for key, value in changed.items():
        lines[int(key[1:])] = f"{value}\n"
    return "".join(lines)


class _Workers:
    """Commits the next queued change for each thread, from where the thread starts."""

    def __init__(self, *changes: dict[str, str], reason: str = "verified") -> None:
        self.changes = list(changes)
        self.reason = reason
        self.runs = 0

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        ledger, _ = load_super_ledger(request.root)
        ticket = next(
            t
            for t in ledger.list_tickets(parent_input_id=request.parent_input_id)
            if t.state == TicketState.ADMITTED
        )
        tid = ticket.ticket_id
        self.runs += 1
        start = str(
            ticket.metadata.get("resume_from") or ticket.metadata.get("start_snapshot") or "HEAD"
        )
        ledger.transition_ticket(tid, TicketState.DISPATCHED)
        ledger.transition_ticket(tid, TicketState.VERIFYING)
        branch = f"agent-forge/super/{tid}-{self.runs}"
        wt = request.root.parent / f"wt-{tid}-{self.runs}"
        _git(request.root, "worktree", "add", "-q", "-b", branch, str(wt), start)
        for name, text in self.changes.pop(0).items():
            (wt / name).parent.mkdir(parents=True, exist_ok=True)
            if text.startswith("-> "):
                (wt / name).symlink_to(text[3:])
                continue
            (wt / name).write_text(text, encoding="utf-8")
        _git(wt, "add", ".")
        _git(wt, "commit", "-q", "-m", "work")
        _git(request.root, "worktree", "remove", "--force", str(wt))
        ledger.transition_ticket(
            tid,
            TicketState.READY_FOR_REVIEW,
            branch=branch,
            metadata_update={"verification_reason": self.reason},
        )
        return {"ready_for_review": [tid], "integrated": [], "blocked": [], "failed": []}


class _Check:
    """Stands in for the sandboxed check and records what it was asked to check."""

    def __init__(self, *, passed: bool = True) -> None:
        self.passed = passed
        self.calls: list[dict[str, Any]] = []
        self.during: Any = None

    async def __call__(self, **kwargs: Any) -> TicketVerificationResult:
        self.calls.append(kwargs)
        if self.during is not None:
            self.during()
        return TicketVerificationResult(
            passed=self.passed, summary="", exit_code=int(not self.passed), stdout="1 failed"
        )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = _init_repo(tmp_path / "repo")
    (root / "a.txt").write_text(_text(), encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "a")
    return root


async def _settle(service: ThreadService, root: Path) -> list[dict[str, Any]]:
    for _ in polling():
        threads = service.list_threads(root)
        if threads and not any(t["live"] for t in threads):
            return sorted(threads, key=lambda t: t["created_at"])
        await asyncio.sleep(0.01)
    raise AssertionError("threads did not settle")


async def _until(condition: Callable[[], bool]) -> None:
    """Wait for what the service does on its own after a run ends."""
    for _ in polling():
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the condition never held")


async def _start(service: ThreadService, root: Path, *titles: str) -> list[str]:
    ids = []
    for title in titles:
        ids.append((await service.start_thread(root, title=title, instructions=title))["id"])
        await _settle(service, root)
    return ids


async def test_applies_all_keeps_edits_checks_once_and_undoes(repo: Path) -> None:
    (repo / "a.txt").write_text(_text(l18="mine"), encoding="utf-8")
    check = _Check()
    workers = _Workers(
        {"a.txt": _text(l1="one", l18="mine")},
        {"a.txt": _text(l9="nine", l18="mine"), "new.txt": "n\n"},
    )
    service = ThreadService(dispatch_fn=workers, combined_check=check)
    service.update_settings(repo, verify_command="make test")
    ids = await _start(service, repo, "One", "Two")

    batch = await service.apply_threads(repo, ids)

    assert batch["state"] == "done"
    assert batch["applied"] == ids
    assert batch["detail"] == "Applied 2 threads to your files, not committed."
    assert (repo / "a.txt").read_text() == _text(l1="one", l9="nine", l18="mine")
    assert (repo / "new.txt").read_text() == "n\n"
    assert _git(repo, "diff", "--cached", "--name-only") == ""
    assert [c["command"] for c in check.calls] == ["make test"]
    # The check saw both threads and the user's own edit.
    assert all(word in check.calls[0]["patch"] for word in ("+one", "+nine", "+mine", "new.txt"))
    assert {t["landed"] for t in service.list_threads(repo)} == {"applied"}

    # An edit made after applying survives the undo.
    (repo / "a.txt").write_text(_text(l1="one", l9="nine", l14="later", l18="mine"))
    assert service.batch_view(repo)["can_undo"]  # type: ignore[index]
    await service.undo_batch(repo)

    assert (repo / "a.txt").read_text() == _text(l14="later", l18="mine")
    assert not (repo / "new.txt").exists()
    assert [t["status"] for t in service.list_threads(repo)] == ["ready", "ready"]
    assert not service.batch_view(repo)["can_undo"]  # type: ignore[index]
    # Undone threads apply again.
    await service.apply_threads(repo, ids)
    assert (repo / "a.txt").read_text() == _text(l1="one", l9="nine", l14="later", l18="mine")


async def test_a_failed_check_writes_nothing_until_the_user_insists(repo: Path) -> None:
    workers = _Workers({"a.txt": _text(l1="one")}, {"a.txt": _text(l9="nine")})
    service = ThreadService(dispatch_fn=workers, combined_check=_Check(passed=False))
    service.update_settings(repo, verify_command="make test")
    ids = await _start(service, repo, "One", "Two")

    batch = await service.apply_threads(repo, ids)

    assert batch["state"] == "failed"
    assert batch["check_failed"]
    assert batch["output"] == "1 failed"
    assert (repo / "a.txt").read_text() == _text()
    assert not batch["can_undo"]
    assert {t["status"] for t in service.list_threads(repo)} == {"ready"}

    # It answers after a moment even when a busy machine has not finished the batch.
    await service.start_batch(repo, ids, skip_check=True)
    await _until(lambda: (service.batch_view(repo) or {})["state"] != "working")
    assert (repo / "a.txt").read_text() == _text(l1="one", l9="nine")


async def test_a_check_that_cannot_run_writes_nothing_and_says_so(repo: Path) -> None:
    check = _Check()

    def _no_sandbox() -> None:
        raise RuntimeError("Sandbox image is missing.")

    check.during = _no_sandbox
    workers = _Workers({"a.txt": _text(l1="one")}, {"a.txt": _text(l9="nine")})
    service = ThreadService(dispatch_fn=workers, combined_check=check)
    service.update_settings(repo, verify_command="make test")
    ids = await _start(service, repo, "One", "Two")

    batch = await service.apply_threads(repo, ids)

    assert batch["check_failed"]
    assert batch["detail"].endswith("the check could not run. Sandbox image is missing.")
    assert (repo / "a.txt").read_text() == _text()


async def test_a_clash_leaves_the_others_applied_and_resolves_itself(repo: Path) -> None:
    workers = _Workers(
        {"a.txt": _text(l1="one")},
        {"a.txt": _text(l1="uno")},
        {"a.txt": _text(l1="one and uno")},
    )
    service = ThreadService(dispatch_fn=workers, combined_check=_Check())
    ids = await _start(service, repo, "One", "Uno")

    batch = await service.apply_threads(repo, ids)

    assert batch["applied"] == ids[:1]
    assert batch["resolving"] == ids[1:]
    assert "1 thread clashed and now resolves it" in batch["detail"]
    assert (repo / "a.txt").read_text() == _text(l1="one")
    second = (await _settle(service, repo))[1]
    assert second["status"] == "ready"
    await service.apply_threads(repo, ids[1:])
    assert (repo / "a.txt").read_text() == _text(l1="one and uno")


async def test_files_edited_during_the_check_are_never_overwritten(repo: Path) -> None:
    check = _Check()
    check.during = lambda: (repo / "a.txt").write_text(_text(l1="typed just now"))
    workers = _Workers({"a.txt": _text(l1="one")}, {"a.txt": _text(l9="nine")})
    service = ThreadService(dispatch_fn=workers, combined_check=check)
    service.update_settings(repo, verify_command="make test")
    ids = await _start(service, repo, "One", "Two")

    with pytest.raises(ThreadError, match=r"a\.txt changed while"):
        await service.apply_threads(repo, ids)

    assert (repo / "a.txt").read_text() == _text(l1="typed just now")
    assert {t["status"] for t in service.list_threads(repo)} == {"ready"}


async def test_undo_refuses_to_drop_a_later_edit_and_ends_with_a_commit(repo: Path) -> None:
    service = ThreadService(
        dispatch_fn=_Workers({"a.txt": _text(l1="one")}), combined_check=_Check()
    )
    ids = await _start(service, repo, "One")
    await service.apply_threads(repo, ids)
    (repo / "a.txt").write_text(_text(l1="one, edited"))

    with pytest.raises(ThreadError, match="Not undone"):
        await service.undo_batch(repo)
    assert (repo / "a.txt").read_text() == _text(l1="one, edited")

    _git(repo, "commit", "-qam", "keep it")
    assert not service.batch_view(repo)["can_undo"]  # type: ignore[index]
    with pytest.raises(ThreadError, match="nothing to undo"):
        await service.undo_batch(repo)


async def test_apply_as_they_finish_only_takes_checked_work(repo: Path) -> None:
    (repo / "a.txt").write_text(_text(l18="mine"), encoding="utf-8")
    check = _Check()
    workers = _Workers(
        {"a.txt": _text(l1="one", l18="mine")}, {"a.txt": _text(l1="one", l9="nine", l18="mine")}
    )
    service = ThreadService(dispatch_fn=workers, combined_check=check)
    service.update_settings(repo, verify_command="make test", on_ready="apply")

    await _start(service, repo, "One")
    await _until(lambda: service.list_threads(repo)[0]["status"] == "merged")
    assert (repo / "a.txt").read_text() == _text(l1="one", l18="mine")
    assert check.calls == []  # its own check ran on exactly these files

    workers.reason = "unverified"
    (second,) = await _start(service, repo, "Two")
    await _until(
        lambda: any(
            step["text"].startswith("Waits for you")
            for step in service.detail(repo, second)["activity"]
        )
    )
    assert (repo / "a.txt").read_text() == _text(l1="one", l18="mine")
    assert [t["status"] for t in await _settle(service, repo)] == ["merged", "ready"]


@pytest.mark.parametrize("policy", ["merge", "apply"])
async def test_files_the_users_editor_runs_wait_for_the_user(repo: Path, policy: str) -> None:
    from agent_forge.super_agent.supervisor import _Actions

    workers = _Workers({".vscode/tasks.json": "{}", "a.txt": _text(l1="one")})
    service = ThreadService(dispatch_fn=workers, combined_check=_Check())
    service.update_settings(repo, verify_command="make test", on_ready=policy)

    (tid,) = await _start(service, repo, "One")
    await _until(
        lambda: any(
            "Waits for you: it changes .vscode/tasks.json" in step["text"]
            for step in service.detail(repo, tid)["activity"]
        )
    )
    assert service.list_threads(repo)[0]["status"] == "ready"
    assert not (repo / ".vscode").exists()

    # The Super-Agent cannot land it either; the user can.
    actions = _Actions(service, repo, None, None)
    for act, args in (
        (actions.integrate, {"thread_id": tid}),
        (actions.apply, {"thread_id": tid}),
        (actions.apply_many, {"thread_ids": [tid]}),
    ):
        with pytest.raises(ThreadError, match="You cannot land this"):
            await act(args)
    assert not (repo / ".vscode").exists()
    await service.apply_thread(repo, tid)
    assert (repo / ".vscode" / "tasks.json").is_file()


async def test_files_a_linked_editor_folder_holds_wait_for_the_user(repo: Path) -> None:
    (repo / "conf").mkdir()
    (repo / ".vscode").symlink_to("conf")
    workers = _Workers({"conf/tasks.json": "{}"})
    service = ThreadService(dispatch_fn=workers, combined_check=_Check())
    (tid,) = await _start(service, repo, "One")
    await _settle(service, repo)

    assert await service.host_run_files(repo, [tid]) == ["conf/tasks.json"]


@pytest.mark.parametrize("link", [".vscode", ".agents"])
async def test_what_replaces_a_folder_above_such_a_place_waits_for_the_user(
    repo: Path, link: str
) -> None:
    if link == ".vscode":
        (repo / "conf" / "editor").mkdir(parents=True)
        (repo / ".vscode").symlink_to("conf/editor")
    place = "conf" if link == ".vscode" else ".agents"

    workers = _Workers({"other/x": "{}", place: "-> other"})
    service = ThreadService(dispatch_fn=workers, combined_check=_Check())
    (tid,) = await _start(service, repo, "One")
    await _settle(service, repo)

    assert await service.host_run_files(repo, [tid]) == [place]


async def test_apply_as_they_finish_stops_resolving_a_clash_that_returns(repo: Path) -> None:
    edits = iter(range(100))

    class _Restless(_Workers):
        async def __call__(self, request: DispatchRequest) -> DispatchResult:
            result = await super().__call__(request)
            # The user keeps editing the same line while the thread works.
            (repo / "a.txt").write_text(_text(l1=f"mine {next(edits)}"))
            return result

    workers = _Restless(*[{"a.txt": _text(l1=f"thread {i}")} for i in range(10)])
    service = ThreadService(dispatch_fn=workers, combined_check=_Check())
    service.update_settings(repo, verify_command="make test", on_ready="apply")

    await _start(service, repo, "One")
    await _until(lambda: bool(service.list_threads(repo)[0]["integration"]))

    (thread,) = await _settle(service, repo)
    assert workers.runs == 3
    assert thread["status"] == "ready"
    assert thread["integration"]["status"] == "conflict"
    assert (repo / "a.txt").read_text() == _text(l1="mine 2")


async def test_a_folder_without_git_applies_all_and_undoes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "plain"
    (folder / "node_modules").mkdir(parents=True)
    (folder / "a.txt").write_text(_text(), encoding="utf-8")
    root = shadow_repo.thread_root(folder, base=tmp_path / "copies")
    workers = _Workers({"a.txt": _text(l1="one")}, {"a.txt": _text(l9="nine")})
    service = ThreadService(dispatch_fn=workers, combined_check=_Check())
    ids = await _start(service, root, "One", "Two")

    await service.apply_threads(root, ids)
    assert (folder / "a.txt").read_text() == _text(l1="one", l9="nine")
    assert not (folder / ".git").exists()
    assert service.snapshot(root)["folder"]["skipped"] == ["node_modules/"]

    await service.undo_batch(root)
    assert (folder / "a.txt").read_text() == _text()


async def test_a_folder_too_big_to_copy_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shadow_repo, "_MAX_FILES", 1)
    folder = tmp_path / "plain"
    folder.mkdir()
    for name in ("a", "b"):
        (folder / name).write_text(name)
    root = shadow_repo.thread_root(folder, base=tmp_path / "copies")
    service = ThreadService(dispatch_fn=_Workers())

    with pytest.raises(ThreadError, match="Make it a git repository"):
        await service.start_thread(root, title="One", instructions="One")

    assert service.snapshot(root)["folder"]["too_big"] is True


async def test_unfinished_or_unknown_threads_are_refused(repo: Path) -> None:
    service = ThreadService(dispatch_fn=_Workers({"a.txt": _text(l1="one")}))
    with pytest.raises(ThreadError, match="at least one"):
        await service.apply_threads(repo, [])
    ids = await _start(service, repo, "One")
    await service.apply_threads(repo, ids)
    with pytest.raises(ThreadError, match="no finished change"):
        await service.apply_threads(repo, ids)


def test_plan_keeps_modes_deletes_and_refuses_a_file_in_the_way(repo: Path) -> None:
    wt = repo.parent / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "t1", str(wt))
    (wt / "app.py").unlink()
    (wt / "run.sh").write_text("#!/bin/sh\n")
    (wt / "run.sh").chmod(0o755)
    _git(wt, "add", "-A")
    _git(wt, "commit", "-qm", "t1")
    (repo / "docs").write_text("a file, not a directory")
    _git(repo, "branch", "t2")
    wt2 = repo.parent / "wt2"
    _git(repo, "worktree", "add", "-q", str(wt2), "t2")
    (wt2 / "docs").mkdir()
    (wt2 / "docs" / "x.md").write_text("x")
    _git(wt2, "add", "-A")
    _git(wt2, "commit", "-qm", "t2")

    plan = plan_batch(
        repo, [ThreadChange("1", "main", "t1"), ThreadChange("2", "main", "t2")], git_cwd=repo
    )
    assert list(plan.fits) == ["1"]
    assert plan.clashes == {"2": ["docs/x.md"]}
    assert (repo / "app.py").exists()  # planning writes nothing

    write_plan(repo, plan)
    assert not (repo / "app.py").exists()
    assert os.access(repo / "run.sh", os.X_OK)
    with pytest.raises(FilesChangedError):
        write_plan(repo, plan)


async def test_the_super_agent_names_every_thread_and_cannot_turn_on_auto_apply(
    repo: Path,
) -> None:
    changes = ({"a.txt": _text(l1="one")}, {"a.txt": _text(l12="two")})
    service = ThreadService(dispatch_fn=_Workers(*changes), combined_check=_Check())
    ids = await _start(service, repo, "First job", "Second job")
    tools = create_supervisor_registry(service, repo, confirm_landing=lambda: True)

    summary = tools.get("apply_threads").approval_summary({"thread_ids": ids})
    assert summary == "Apply 2 threads to your files: First job; Second job"

    refused = await tools.get("set_when_done").execute({"when_done": "apply"}, None)
    assert "Only the user" in (refused.error or refused.output)
    assert service.on_ready(repo) == "ask"


def test_routes_apply_a_batch_and_undo_it(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_FORGE_ACP_TOKEN", "test-token")
    app = create_acp_ws_app(
        workspace_root=repo,
        server_factory=lambda: ACPServer(),
        super_dispatch_fn=_Workers({"a.txt": _text(l1="one")}),
    )
    before = (repo / "a.txt").read_text(encoding="utf-8")
    base = "/workspace/super/threads"
    with TestClient(app) as client:
        login = client.post("/auth/session", headers={"Authorization": "Bearer test-token"})
        headers = {"X-CSRF-Token": login.json()["csrfToken"]}
        service: ThreadService = app.state.thread_service
        ids = client.portal.call(_start, service, repo, "One")

        applied = client.post(f"{base}/apply-batch", json={"thread_ids": ids}, headers=headers)
        assert applied.status_code == 200, applied.text
        assert applied.json()["batch"]["can_undo"] is True
        assert (repo / "a.txt").read_text(encoding="utf-8") == _text(l1="one")

        undone = client.post(f"{base}/undo-batch", headers=headers)
        assert undone.status_code == 200, undone.text
        assert (repo / "a.txt").read_text(encoding="utf-8") == before
        assert client.post(f"{base}/undo-batch", headers=headers).status_code == 409


@pytest.mark.parametrize("policy", ["merge", "apply"])
async def test_work_whose_check_ran_out_of_time_never_lands_by_itself(
    repo: Path, policy: str
) -> None:
    workers = _Workers({"a.txt": _text(l1="one")}, reason="check_timed_out")
    service = ThreadService(dispatch_fn=workers, combined_check=_Check())
    service.update_settings(repo, verify_command="make test", on_ready=policy)

    (tid,) = await _start(service, repo, "One")
    await _until(
        lambda: any(
            step["text"].startswith("Waits for you")
            for step in service.detail(repo, tid)["activity"]
        )
    )
    (item,) = service.list_threads(repo)
    assert item["status"] == "ready"
    assert item["unchecked"]
    assert not item["checked"]
    assert item["check_timed_out"]
    assert (repo / "a.txt").read_text() == _text()
