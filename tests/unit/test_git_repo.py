"""Tests for Studio's git repository summary (branch, sync state, remote links)."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from agent_forge.acp.git_repo import (
    parse_branch_header,
    parse_remote_urls,
    pick_remote,
    remote_links,
)
from agent_forge.acp.workspace import WorkspaceBridge
from agent_forge.git_remote import describe_remote

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("## main", {"branch": "main", "upstream": "", "ahead": 0, "behind": 0}),
        (
            "## main...origin/main [ahead 2, behind 1]",
            {"branch": "main", "upstream": "origin/main", "ahead": 2, "behind": 1},
        ),
        ("## feat/x...origin/feat/x [behind 3]", {"branch": "feat/x", "behind": 3, "ahead": 0}),
        ("## feat/x...origin/feat/x [gone]", {"upstream_gone": True, "upstream": "origin/feat/x"}),
        ("## HEAD (no branch)", {"branch": "", "detached": True}),
        ("## No commits yet on main", {"branch": "main", "unborn": True}),
        ("## Initial commit on dev", {"branch": "dev", "unborn": True}),
    ],
)
def test_parse_branch_header(line: str, expected: dict[str, object]) -> None:
    header = parse_branch_header(line)
    for key, value in expected.items():
        assert getattr(header, key) == value, key


@pytest.mark.parametrize(
    ("url", "kind", "host", "path", "web_url"),
    [
        (
            "git@github.com:akoita/agent-forge.git",
            "github",
            "github.com",
            "akoita/agent-forge",
            "https://github.com/akoita/agent-forge",
        ),
        (
            "https://github.com/akoita/agent-forge",
            "github",
            "github.com",
            "akoita/agent-forge",
            "https://github.com/akoita/agent-forge",
        ),
        (
            "ssh://git@gitlab.example.com:2222/group/sub/app.git",
            "gitlab",
            "gitlab.example.com",
            "group/sub/app",
            "https://gitlab.example.com/group/sub/app",
        ),
        (
            "https://bitbucket.org/team/repo.git",
            "bitbucket",
            "bitbucket.org",
            "team/repo",
            "https://bitbucket.org/team/repo",
        ),
        (
            "http://git.local:3000/me/tool.git",
            "other",
            "git.local",
            "me/tool",
            "http://git.local:3000/me/tool",
        ),
        ("/srv/git/repo.git", "local", "", "/srv/git/repo.git", ""),
        ("file:///srv/git/repo.git", "local", "", "/srv/git/repo.git", ""),
        ("C:\\repos\\app", "local", "", "C:\\repos\\app", ""),
    ],
)
def test_describe_remote(url: str, kind: str, host: str, path: str, web_url: str) -> None:
    remote = describe_remote("origin", url)
    assert (remote.kind, remote.host, remote.path, remote.web_url) == (kind, host, path, web_url)


def test_describe_remote_strips_credentials() -> None:
    remote = describe_remote("origin", "https://bot:ghp_secret@github.com/o/r.git")
    assert "ghp_secret" not in remote.url
    assert "bot" not in remote.url
    assert remote.url == "https://github.com/o/r.git"


def test_github_links_need_a_pushed_branch() -> None:
    remote = describe_remote("origin", "git@github.com:o/r.git")
    links = remote_links(remote, branch="feat/a b", pushed=True, commit="abc")
    assert links == {
        "repo": "https://github.com/o/r",
        "branch": "https://github.com/o/r/tree/feat/a%20b",
        "pulls": "https://github.com/o/r/pulls?q=is:pr%20head:feat/a%20b",
        "new_pull": "https://github.com/o/r/compare/feat/a%20b?expand=1",
        "commit": "https://github.com/o/r/commit/abc",
    }
    assert remote_links(remote, branch="main", pushed=False, commit="") == {
        "repo": "https://github.com/o/r"
    }


def test_gitlab_and_bitbucket_links() -> None:
    gitlab = describe_remote("origin", "https://gitlab.com/g/p.git")
    links = remote_links(gitlab, branch="dev", pushed=True, commit="c1")
    assert links["pulls"] == "https://gitlab.com/g/p/-/merge_requests?source_branch=dev"
    assert links["commit"] == "https://gitlab.com/g/p/-/commit/c1"
    bitbucket = describe_remote("origin", "git@bitbucket.org:t/r.git")
    assert remote_links(bitbucket, branch="dev", pushed=True, commit="")["new_pull"] == (
        "https://bitbucket.org/t/r/pull-requests/new?source=dev"
    )


def test_other_and_local_hosts_get_only_safe_links() -> None:
    other = describe_remote("origin", "https://git.example.org/me/r.git")
    assert remote_links(other, branch="main", pushed=True, commit="c") == {
        "repo": "https://git.example.org/me/r"
    }
    local = describe_remote("origin", "/srv/r.git")
    assert remote_links(local, branch="main", pushed=True, commit="c") == {}


def test_pick_remote_prefers_upstream_then_origin() -> None:
    remotes = parse_remote_urls(
        "remote.origin.url git@github.com:o/r.git\nremote.up/stream.url https://x/y.git\n"
    )
    assert remotes == {"origin": "git@github.com:o/r.git", "up/stream": "https://x/y.git"}
    assert pick_remote(remotes, "up/stream/main") == "up/stream"
    assert pick_remote(remotes, "") == "origin"
    assert pick_remote({"fork": "u"}, "") == "fork"
    assert pick_remote({}, "") == ""


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    _git(tmp_path, "init", "-q", "-b", "main", str(work))
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "T")
    (work / "a.txt").write_text("1\n")
    _git(work, "add", "a.txt")
    _git(work, "commit", "-q", "-m", "first")
    _git(work, "remote", "add", "origin", str(remote))
    _git(work, "push", "-q", "-u", "origin", "main")
    return work


async def test_git_status_reports_sync_state_and_head(repo: Path) -> None:
    (repo / "a.txt").write_text("2\n")
    _git(repo, "commit", "-qam", "second")
    (repo / "new.txt").write_text("x\n")
    status = await WorkspaceBridge(repo).git_status()
    assert status["is_repo"] is True
    assert status["branch"] == "main"
    assert status["upstream"] == "origin/main"
    assert (status["ahead"], status["behind"]) == (1, 0)
    assert status["head"]["subject"] == "second"
    assert len(status["head"]["short_sha"]) >= 7
    assert status["remote"]["name"] == "origin"
    assert status["remote"]["kind"] == "local"
    assert {"index": "?", "worktree": "?", "path": "new.txt"} in status["entries"]


async def test_git_status_detached_and_github_remote(repo: Path) -> None:
    _git(repo, "remote", "set-url", "origin", "https://tok@github.com/o/r.git")
    _git(repo, "checkout", "-q", "--detach")
    status = await WorkspaceBridge(repo).git_status()
    assert status["detached"] is True
    assert status["branch"] == ""
    assert status["remote"]["url"] == "https://github.com/o/r.git"
    assert status["remote"]["links"]["commit"].endswith(status["head"]["sha"])
    assert "branch" not in status["remote"]["links"]


async def test_git_status_outside_a_repo(tmp_path: Path) -> None:
    status = await WorkspaceBridge(tmp_path).git_status()
    assert status == {"is_repo": False, "branch": "", "entries": []}


async def test_git_status_links_the_upstream_branch_name(repo: Path) -> None:
    _git(repo, "remote", "set-url", "origin", "git@github.com:o/r.git")
    _git(repo, "checkout", "-q", "-b", "local-name", "--track", "origin/main")
    status = await WorkspaceBridge(repo).git_status()
    assert status["branch"] == "local-name"
    assert status["remote"]["links"]["branch"] == "https://github.com/o/r/tree/main"
