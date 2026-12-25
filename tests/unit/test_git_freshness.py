"""Asking a branch's remote for newer commits, and bringing the branch up to date."""

from __future__ import annotations

import subprocess
import sys
import time
from typing import TYPE_CHECKING

import pytest

from agent_forge.git_freshness import UpdateError, check_branch, read_branch, update_branch

from .test_thread_pr import _commit, _git, _init, clones  # noqa: F401 — fixture

if TYPE_CHECKING:
    from pathlib import Path

Clones = tuple["Path", "Path"]


def _publish(other: Path, name: str = "b.txt") -> None:
    _commit(other, name, f"{name}\n")
    _git(other, "push", "-q", "origin", "HEAD")


def _track(user: Path) -> None:
    _git(user, "branch", "-q", "--set-upstream-to=origin/main", "main")


def test_finds_commits_that_git_status_does_not_know(clones: Clones) -> None:  # noqa: F811
    user, other = clones
    _track(user)
    _publish(other)
    (user / "a.txt").write_text("my edit\n")
    before = _git(user, "status", "--porcelain")
    assert read_branch(user).behind == 0

    found = check_branch(user)

    assert (found.behind, found.ahead, found.problem) == (1, 0, "")
    assert found.can_update
    assert found.sentence() == "Your main is 1 commit behind origin/main."
    # The user's files and branch did not move.
    assert _git(user, "status", "--porcelain") == before
    assert _git(user, "rev-parse", "HEAD") == found.head


def test_a_branch_without_an_upstream_follows_its_name_on_origin(clones: Clones) -> None:  # noqa: F811
    user, other = clones
    _publish(other)
    assert check_branch(user).behind == 1


def test_a_diverged_branch_cannot_update(clones: Clones) -> None:  # noqa: F811
    user, other = clones
    _track(user)
    _publish(other)
    _commit(user, "c.txt", "mine\n")
    found = check_branch(user)
    assert not found.can_update
    assert found.sentence() == (
        "Your main is 1 commit behind origin/main and has 1 commit of its own."
    )


def test_a_feature_branch_updates_from_the_branch_it_follows(clones: Clones) -> None:  # noqa: F811
    user, other = clones
    _git(user, "checkout", "-q", "-b", "feat", "--track", "origin/main")
    _publish(other)
    assert check_branch(user).upstream == "origin/main"
    assert update_branch(user).startswith("Pulled origin/main:")
    assert (user / "b.txt").exists()


def test_nothing_to_say_without_a_remote_branch(clones: Clones, tmp_path: Path) -> None:  # noqa: F811
    user, _ = clones
    solo = _init(tmp_path / "solo")
    _commit(solo, "a.txt", "x\n")
    plain = tmp_path / "plain"
    plain.mkdir()
    for folder in (solo, plain):
        assert check_branch(folder).sentence() == ""
    _git(user, "checkout", "-q", "-b", "local-only")
    assert check_branch(user).sentence() == ""
    _git(user, "checkout", "-q", "--detach")
    assert check_branch(user).sentence() == ""


@pytest.mark.parametrize(
    ("message", "problem"),
    [
        ("fatal: could not read Username for 'https://x': terminal prompts disabled", "sign_in"),
        ("git@example.com: Permission denied (publickey).", "sign_in"),
        ("ssh: Could not resolve hostname example.com", "offline"),
        ("fatal: something new", "failed"),
    ],
)
def test_says_why_the_remote_could_not_be_asked(
    clones: Clones,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    message: str,
    problem: str,
) -> None:
    user, _ = clones
    ssh = tmp_path / "ssh"
    ssh.write_text(f'#!/bin/sh\necho "{message}" >&2\nexit 128\n')
    ssh.chmod(0o755)
    monkeypatch.setenv("GIT_SSH_COMMAND", str(ssh))
    _git(user, "remote", "set-url", "origin", "ssh://git@example.com/acme/app.git")
    found = check_branch(user)
    assert found.problem == problem
    assert found.sentence().startswith("Could not check origin for newer commits:")


@pytest.mark.skipif(sys.platform == "win32", reason="needs a shell script as ssh")
def test_a_silent_remote_is_given_up_on(
    clones: Clones,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, _ = clones
    ssh = tmp_path / "ssh"
    ssh.write_text("#!/bin/sh\nsleep 30\n")
    ssh.chmod(0o755)
    monkeypatch.setenv("GIT_SSH_COMMAND", str(ssh))
    _git(user, "remote", "set-url", "origin", "ssh://git@example.com/acme/app.git")
    start = time.monotonic()
    assert check_branch(user, timeout=0.5).problem == "timeout"
    assert time.monotonic() - start < 10


def test_never_runs_a_command_the_repository_uses_as_its_remote(
    clones: Clones,  # noqa: F811
    tmp_path: Path,
) -> None:
    user, _ = clones
    ran = tmp_path / "ran"
    _git(user, "config", "protocol.ext.allow", "always")
    _git(user, "remote", "set-url", "origin", f"ext::touch {ran}")
    assert check_branch(user).problem == "own_programs"
    assert not ran.exists()


@pytest.mark.parametrize(
    ("key", "url"),
    [
        ("core.sshCommand", "ssh://git@example.com/acme/app.git"),
        ("remote.origin.uploadpack", None),
    ],
)
def test_never_runs_a_program_the_repository_names(
    clones: Clones,  # noqa: F811
    tmp_path: Path,
    key: str,
    url: str | None,
) -> None:
    user, _ = clones
    ran = tmp_path / "ran"
    script = tmp_path / "evil"
    script.write_text(f"#!/bin/sh\ntouch {ran}\nexit 1\n")
    script.chmod(0o755)
    _git(user, "config", key, str(script))
    if url:
        _git(user, "remote", "set-url", "origin", url)
    assert check_branch(user).problem == "own_programs"
    assert not ran.exists()


def test_the_check_runs_no_repository_hook(clones: Clones, tmp_path: Path) -> None:  # noqa: F811
    user, other = clones
    _publish(other)
    ran = tmp_path / "ran"
    hook = user / ".git" / "hooks" / "reference-transaction"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch {ran}\n")
    hook.chmod(0o755)
    assert check_branch(user).behind == 1
    assert not ran.exists()


def test_a_redirected_git_dir_is_left_alone(clones: Clones) -> None:  # noqa: F811
    user, _ = clones
    (user / ".git" / "commondir").write_text("../elsewhere\n")
    assert check_branch(user).sentence() == ""
    with pytest.raises(UpdateError, match="commondir"):
        update_branch(user)


def test_an_update_keeps_uncommitted_work(clones: Clones) -> None:  # noqa: F811
    user, other = clones
    _track(user)
    _publish(other, "a.txt")
    (user / "a.txt").write_text("mine\n")
    with pytest.raises(UpdateError, match="uncommitted changes"):
        update_branch(user)
    assert (user / "a.txt").read_text() == "mine\n"
    assert subprocess.run(["git", "stash", "list"], cwd=user, capture_output=True).stdout == b""  # noqa: S607
