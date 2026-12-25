"""A killed program's cache folders are removed; a living program's never are."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox import cache_folders
from agent_forge.sandbox.base import create_setup_cache_dir

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(cache_folders.fcntl is None, reason="needs fcntl")

_OTHER_PROGRAM = textwrap.dedent(
    """
    import sys, tempfile
    tempfile.tempdir = sys.argv[1]
    from agent_forge.sandbox import cache_folders
    cache_folders.remove_leftover_folders = lambda *a, **k: []
    folder = cache_folders.new_cache_folder()
    (folder / "kept.txt").write_text("x")
    print(folder, flush=True)
    sys.stdin.read()
    """
)


@pytest.fixture
def temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty temporary directory, and a program that has not marked anything yet."""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(cache_folders, "_owner", None)
    # Keep the background cleanup out: each test calls it when it wants it.
    monkeypatch.setattr(cache_folders, "_cleared", True)
    yield tmp_path
    if cache_folders._owner is not None:
        os.close(cache_folders._owner[1])


def _start_other_program(temp: Path) -> tuple[subprocess.Popen[str], Path]:
    from pathlib import Path as _Path

    program = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _OTHER_PROGRAM, str(temp)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert program.stdout is not None
    return program, _Path(program.stdout.readline().strip())


def test_a_killed_programs_folders_are_removed(temp: Path) -> None:
    program, folder = _start_other_program(temp)
    assert folder.is_dir()
    program.kill()
    program.wait()

    removed = cache_folders.remove_leftover_folders()

    assert removed == [folder]
    assert not folder.exists()
    assert list(temp.iterdir()) == []


def test_a_living_programs_folders_are_never_touched(temp: Path) -> None:
    program, folder = _start_other_program(temp)
    try:
        assert cache_folders.remove_leftover_folders() == []
        assert (folder / "kept.txt").read_text() == "x"
    finally:
        program.kill()
        program.wait()


def test_this_programs_own_folders_are_kept(temp: Path) -> None:
    first = cache_folders.new_cache_folder()
    second = cache_folders.new_cache_folder()

    assert cache_folders.remove_leftover_folders() == []
    assert first.is_dir()
    assert second.is_dir()
    assert first != second
    # One lock file serves every folder of the program.
    assert len(list(temp.glob("*.lock"))) == 1
    assert first.stat().st_mode & 0o777 == 0o700


def test_a_folder_with_no_owner_is_left_alone(temp: Path) -> None:
    older = temp / "agent-forge-cache-abcd1234"
    older.mkdir()

    assert cache_folders.remove_leftover_folders() == []
    assert older.is_dir()


def test_a_link_is_not_followed(temp: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    outside = tmp_path_factory.mktemp("outside")
    (outside / "precious.txt").write_text("keep")
    owner = "0123456789abcdef"
    (temp / f"agent-forge-cache-{owner}.lock").touch()
    (temp / f"agent-forge-cache-{owner}-link").symlink_to(outside, target_is_directory=True)
    other = tmp_path_factory.mktemp("other-lock") / "real.lock"
    other.touch()
    (temp / "agent-forge-cache-fedcba9876543210.lock").symlink_to(other)

    assert cache_folders.remove_leftover_folders() == []

    assert (outside / "precious.txt").read_text() == "keep"
    assert other.exists()


def test_a_lock_taken_before_its_owner_locked_it_is_replaced(
    temp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_flock = cache_folders.fcntl.flock
    calls = []

    def flock_after_a_cleanup(fd: int, how: int) -> None:
        if not calls:
            # A cleanup of another program runs between the creation and the lock.
            for lock in temp.glob("*.lock"):
                lock.unlink()
        calls.append(how)
        real_flock(fd, how)

    monkeypatch.setattr(cache_folders.fcntl, "flock", flock_after_a_cleanup)

    folder = cache_folders.new_cache_folder()

    monkeypatch.setattr(cache_folders.fcntl, "flock", real_flock)
    locks = list(temp.glob("*.lock"))
    assert len(locks) == 1
    assert folder.name.startswith(locks[0].name.removesuffix(".lock") + "-")
    assert cache_folders.remove_leftover_folders() == []
    assert folder.is_dir()


def test_the_first_folder_starts_a_cleanup(temp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program, folder = _start_other_program(temp)
    program.kill()
    program.wait()
    monkeypatch.setattr(cache_folders, "_cleared", False)

    mine = create_setup_cache_dir()
    for thread in cache_folders.threading.enumerate():
        if thread.name == "agent-forge-cache-cleanup":
            thread.join(timeout=10)

    assert not folder.exists()
    assert (temp / mine.split("/")[-1] / "home").is_dir()
