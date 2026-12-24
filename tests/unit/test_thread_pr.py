"""Thread pull requests: opening, reading their state, and pulling the merge (#584).

``pull_current_branch`` runs in the user's own working tree, so these tests use
real repositories with a local bare ``origin`` and check that nothing the user
has is lost.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx

from agent_forge.super_agent import thread_pr
from agent_forge.super_agent.thread_pr import (
    PullRequestError,
    folder_info,
    open_pull_request,
    pull_current_branch,
    pull_request_state,
)
from agent_forge.tools.base import ToolResult

if TYPE_CHECKING:
    from pathlib import Path

_API = "https://api.github.com/repos/acme/app/pulls/7"
_PR = "https://github.com/acme/app/pull/7"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _commit(root: Path, name: str, text: str) -> str:
    (root / name).write_text(text)
    _git(root, "add", name)
    _git(root, "commit", "-qm", f"edit {name}")
    return _git(root, "rev-parse", "--short", "HEAD")


def _init(root: Path) -> Path:
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "T")
    _git(root, "config", "commit.gpgsign", "false")
    return root


@pytest.fixture
def clones(tmp_path: Path) -> tuple[Path, Path]:
    """A user's clone and a second clone that pushes 'merged' work to the shared origin."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)  # noqa: S603, S607
    user = _init(tmp_path / "user")
    _commit(user, "a.txt", "one\n")
    _git(user, "remote", "add", "origin", str(origin))
    _git(user, "push", "-q", "origin", "main")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True)  # noqa: S603, S607
    _git(other, "config", "user.email", "t@example.com")
    _git(other, "config", "user.name", "T")
    _git(other, "config", "commit.gpgsign", "false")
    return user, other


# ── pull_current_branch ─────────────────────────────────────────────────


def test_pull_fast_forwards(clones: tuple[Path, Path]) -> None:
    user, other = clones
    before = _git(user, "rev-parse", "--short", "HEAD")
    after = _commit(other, "a.txt", "two\n")
    _git(other, "push", "-q", "origin", "main")
    assert pull_current_branch(user) == f"Pulled origin/main: {before} to {after}."
    assert (user / "a.txt").read_text() == "two\n"


def test_pull_when_up_to_date(clones: tuple[Path, Path]) -> None:
    user, _ = clones
    assert pull_current_branch(user) == "main is already up to date with origin."


def test_pull_keeps_unrelated_uncommitted_work(clones: tuple[Path, Path]) -> None:
    user, other = clones
    _commit(other, "b.txt", "new\n")
    _git(other, "push", "-q", "origin", "main")
    (user / "a.txt").write_text("my edit\n")
    pull_current_branch(user)
    assert (user / "a.txt").read_text() == "my edit\n"
    assert (user / "b.txt").read_text() == "new\n"


def test_pull_refuses_to_overwrite_uncommitted_work(clones: tuple[Path, Path]) -> None:
    user, other = clones
    _commit(other, "a.txt", "theirs\n")
    _git(other, "push", "-q", "origin", "main")
    (user / "a.txt").write_text("mine\n")
    with pytest.raises(PullRequestError, match="uncommitted changes"):
        pull_current_branch(user)
    assert (user / "a.txt").read_text() == "mine\n"
    assert _git(user, "stash", "list") == ""


def test_pull_refuses_diverged_branches(clones: tuple[Path, Path]) -> None:
    user, other = clones
    _commit(other, "a.txt", "theirs\n")
    _git(other, "push", "-q", "origin", "main")
    mine = _commit(user, "c.txt", "mine\n")
    with pytest.raises(PullRequestError, match="cannot fast-forward"):
        pull_current_branch(user)
    assert _git(user, "rev-parse", "--short", "HEAD") == mine


def test_pull_needs_a_branch(clones: tuple[Path, Path]) -> None:
    user, _ = clones
    _git(user, "checkout", "-q", "--detach")
    with pytest.raises(PullRequestError, match="Check out a branch first"):
        pull_current_branch(user)


def test_pull_needs_an_origin(tmp_path: Path) -> None:
    repo = _init(tmp_path / "solo")
    _commit(repo, "a.txt", "x\n")
    with pytest.raises(PullRequestError, match="no 'origin' remote"):
        pull_current_branch(repo)


def test_pull_reports_a_branch_missing_on_origin(clones: tuple[Path, Path]) -> None:
    user, _ = clones
    _git(user, "checkout", "-qb", "local-only")
    with pytest.raises(PullRequestError, match="Could not fetch local-only from origin"):
        pull_current_branch(user)


# ── folder_info ─────────────────────────────────────────────────────────


def test_folder_info_outside_git(tmp_path: Path) -> None:
    assert folder_info(tmp_path) == {"git": False, "remote": "", "branch": ""}


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        (None, ""),
        ("https://github.com/acme/app.git", "github"),
        ("git@github.com:acme/app.git", "github"),
        ("https://gitlab.com/acme/app.git", "other"),
    ],
)
def test_folder_info_remote_kind(tmp_path: Path, url: str | None, kind: str) -> None:
    repo = _init(tmp_path / "r")
    _commit(repo, "a.txt", "x\n")
    if url:
        _git(repo, "remote", "add", "origin", url)
    assert folder_info(repo) == {"git": True, "remote": kind, "branch": "main"}


def test_folder_info_detached(tmp_path: Path) -> None:
    repo = _init(tmp_path / "r")
    _commit(repo, "a.txt", "x\n")
    _git(repo, "checkout", "-q", "--detach")
    assert folder_info(repo)["branch"] == ""


# ── open_pull_request ───────────────────────────────────────────────────


@pytest.fixture
def github_repo(tmp_path: Path) -> Path:
    repo = _init(tmp_path / "gh")
    _commit(repo, "a.txt", "x\n")
    _git(repo, "remote", "add", "origin", "https://github.com/acme/app.git")
    return repo


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Record what the push and create-PR tools are asked to do."""
    calls: dict[str, Any] = {
        "push": ToolResult(output="pushed", exit_code=0),
        "create": ToolResult(output=f"Created {_PR}\n", exit_code=0),
    }

    async def _push(_self: object, args: dict[str, Any], sandbox: Any) -> ToolResult:
        calls["push_args"] = args
        calls["push_root"] = sandbox.host_workspace_path
        return calls["push"]

    async def _create(_self: object, args: dict[str, Any], sandbox: Any) -> ToolResult:
        calls["create_args"] = args
        return calls["create"]

    monkeypatch.setenv("GITHUB_TOKEN", "tok-env")
    monkeypatch.setattr(thread_pr.GitPushTool, "execute", _push)
    monkeypatch.setattr(thread_pr.CreatePRTool, "execute", _create)
    return calls


async def test_open_pull_request_pushes_then_opens_into_the_current_branch(
    github_repo: Path, tools: dict[str, Any]
) -> None:
    _git(github_repo, "checkout", "-qb", "develop")
    url = await open_pull_request(github_repo, branch="thread/t1", title="T", body="B")
    assert url == _PR
    assert tools["push_args"] == {"remote": "origin", "branch": "thread/t1", "set_upstream": False}
    assert tools["push_root"] == str(github_repo)
    assert tools["create_args"] == {
        "title": "T",
        "body": "B",
        "head": "thread/t1",
        "base": "develop",
        "repo": "acme/app",
    }


async def test_open_pull_request_leaves_out_where_the_project_is(
    github_repo: Path, tools: dict[str, Any]
) -> None:
    body = f"Fixes {github_repo}/a.txt, seen in /home/zelda/log.txt"
    await open_pull_request(github_repo, branch="thread/t1", title="T", body=body)
    assert tools["create_args"]["body"] == "Fixes ./a.txt, seen in ~/log.txt"


async def test_open_pull_request_without_a_url_in_the_output(
    github_repo: Path, tools: dict[str, Any]
) -> None:
    tools["create"] = ToolResult(output="  opened  \n", exit_code=0)
    assert await open_pull_request(github_repo, branch="b", title="T", body="") == "opened"


async def test_open_pull_request_needs_an_origin(tmp_path: Path, tools: dict[str, Any]) -> None:
    repo = _init(tmp_path / "solo")
    _commit(repo, "a.txt", "x\n")
    with pytest.raises(PullRequestError, match="no 'origin' remote"):
        await open_pull_request(repo, branch="b", title="T", body="")
    assert "push_args" not in tools


async def test_open_pull_request_needs_github(tmp_path: Path, tools: dict[str, Any]) -> None:
    repo = _init(tmp_path / "gl")
    _commit(repo, "a.txt", "x\n")
    _git(repo, "remote", "add", "origin", "https://gitlab.com/acme/app.git")
    with pytest.raises(PullRequestError, match="on GitHub"):
        await open_pull_request(repo, branch="b", title="T", body="")
    assert "push_args" not in tools


async def test_open_pull_request_needs_a_base_branch(
    github_repo: Path, tools: dict[str, Any]
) -> None:
    _git(github_repo, "checkout", "-q", "--detach")
    with pytest.raises(PullRequestError, match="Check out a branch first"):
        await open_pull_request(github_repo, branch="b", title="T", body="")
    assert "push_args" not in tools


async def test_open_pull_request_stops_when_the_push_fails(
    github_repo: Path, tools: dict[str, Any]
) -> None:
    tools["push"] = ToolResult(output="", error="rejected", exit_code=1)
    with pytest.raises(PullRequestError, match="Could not push b: rejected"):
        await open_pull_request(github_repo, branch="b", title="T", body="")
    assert "create_args" not in tools


@pytest.mark.parametrize(
    ("error", "message"), [("Validation Failed", "Validation Failed"), ("", "did not open")]
)
async def test_open_pull_request_reports_a_github_refusal(
    github_repo: Path, tools: dict[str, Any], error: str, message: str
) -> None:
    tools["create"] = ToolResult(output="", error=error, exit_code=1)
    with pytest.raises(PullRequestError, match=message):
        await open_pull_request(github_repo, branch="b", title="T", body="")


# ── pull_request_state ──────────────────────────────────────────────────


@respx.mock
async def test_state_merged() -> None:
    respx.get(_API).respond(json={"merged": True, "merge_commit_sha": "abc", "state": "closed"})
    assert await pull_request_state(_PR) == {"state": "merged", "merge_commit": "abc"}


@respx.mock
@pytest.mark.parametrize("state", ["open", "closed"])
async def test_state_not_merged(state: str) -> None:
    respx.get(_API).respond(json={"merged": False, "state": state})
    assert await pull_request_state(f" {_PR} ") == {"state": state, "merge_commit": ""}


@respx.mock
async def test_state_sends_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(thread_pr, "github_token", lambda: "tok")
    route = respx.get(_API).respond(json={"state": "open"})
    await pull_request_state(_PR)
    assert route.calls.last.request.headers["Authorization"] == "Bearer tok"


@respx.mock
async def test_state_without_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(thread_pr, "github_token", lambda: None)
    route = respx.get(_API).respond(json={"state": "open"})
    await pull_request_state(_PR)
    assert "Authorization" not in route.calls.last.request.headers


@respx.mock
async def test_state_http_error() -> None:
    respx.get(_API).respond(404)
    with pytest.raises(PullRequestError, match="GitHub answered 404"):
        await pull_request_state(_PR)


@respx.mock
async def test_state_network_error() -> None:
    respx.get(_API).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(PullRequestError, match="Could not reach GitHub"):
        await pull_request_state(_PR)


@pytest.mark.parametrize(
    "url", ["https://gitlab.com/acme/app/-/merge_requests/7", "https://github.com/acme/app/7"]
)
async def test_state_rejects_other_urls(url: str) -> None:
    with pytest.raises(PullRequestError, match="Not a GitHub pull request URL"):
        await pull_request_state(url)
