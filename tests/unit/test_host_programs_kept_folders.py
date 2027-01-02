"""The folders agents worked in are known to later runs."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from agent_forge import config, host_programs
from agent_forge.doctor import _check_own_place

pytestmark = pytest.mark.skipif(os.name == "nt", reason="uses POSIX executable files")


def _program(folder: Path, name: str = "sometool") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    program = folder / name
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    return program


def _next_run() -> None:
    host_programs.forget_writable_folders()


def _kept() -> Path:
    return config.USER_CONFIG_DIR / "agent-folders.json"


def test_a_folder_of_an_earlier_run_is_still_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    _program(project / "bin")
    monkeypatch.setenv("PATH", str(project / "bin"))
    host_programs.sandbox_can_write(project)
    _next_run()

    assert host_programs.find_program("sometool") is None
    assert str(project) not in os.environ["PATH"]
    assert "only inside a project" in host_programs.why_missing("sometool")
    assert stat.S_IMODE(_kept().stat().st_mode) == 0o600


def test_only_folders_an_agent_worked_in_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    for name in ("home", "looked-at", "gone", "worked-in"):
        (tmp_path / name).mkdir()
    host_programs.sandbox_can_write(tmp_path / "home")
    host_programs.sandbox_can_write(tmp_path / "looked-at", warn=False)
    host_programs.sandbox_can_write(tmp_path / "gone")
    (tmp_path / "gone").rmdir()
    host_programs.sandbox_can_write(tmp_path / "worked-in")

    assert json.loads(_kept().read_text()) == [str(tmp_path / "worked-in")]


@pytest.mark.parametrize("text", ["", "{", "{}", '[1, "relative", null]'])
def test_a_damaged_list_is_ignored_and_replaced(text: str, tmp_path: Path) -> None:
    _kept().parent.mkdir(parents=True, exist_ok=True)
    _kept().write_text(text)
    _next_run()
    assert host_programs.writable_folders() == frozenset()
    host_programs.sandbox_can_write(tmp_path)
    assert str(tmp_path) in json.loads(_kept().read_text())


def test_a_step_back_after_a_link_is_walked_on_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    _program(project / "bin")
    (project / "deep").mkdir()
    (tmp_path / "tools").mkdir()
    _program(tmp_path / "bin")
    (tmp_path / "tools" / "link").symlink_to(project / "deep")
    # As text this is tools/bin; the disk opens project/bin.
    entry = f"{tmp_path}/tools/link/../bin"
    monkeypatch.setenv("PATH", entry)
    host_programs.sandbox_can_write(project)

    assert host_programs.find_program("sometool") is None


def test_a_folder_that_takes_over_the_number_of_a_deleted_one_is_not_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone, new = tmp_path / "gone", tmp_path / "new"
    gone.mkdir()
    host_programs.sandbox_can_write(gone)
    gone.rename(new)  # the same number, as a disk may give out again
    program = _program(new)
    monkeypatch.setenv("PATH", str(new))

    assert host_programs.find_program("sometool") == str(program)


@pytest.mark.parametrize("restart", [False, True])
def test_a_folder_that_became_a_link_does_not_block_where_it_leads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart: bool
) -> None:
    system = tmp_path / "system"
    program = _program(system)
    project = tmp_path / "project"
    (project / "inner").mkdir(parents=True)
    host_programs.sandbox_can_write(project / "inner")
    host_programs.sandbox_can_write(project)
    (project / "inner").rmdir()
    (project / "inner").symlink_to(system)  # as a command in the project can do
    if restart:
        _next_run()

    monkeypatch.setenv("PATH", str(system))
    assert host_programs.find_program("sometool") == str(program)
    # By its name, the folder stays one that a sandbox can write.
    monkeypatch.setenv("PATH", str(project / "inner"))
    assert host_programs.find_program("sometool") is None


def test_a_kept_folder_that_became_a_link_is_still_known_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    system = tmp_path / "system"
    _program(system)
    folder = tmp_path / "folder"
    folder.mkdir()
    host_programs.sandbox_can_write(folder)
    folder.rmdir()
    folder.symlink_to(system)
    _next_run()
    monkeypatch.setenv("PATH", str(folder))
    assert host_programs.find_program("sometool") is None
    assert host_programs.writable_folders() == {str(folder)}


def test_doctor_says_when_agent_forge_is_inside_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert _check_own_place() == []
    monkeypatch.setattr("agent_forge.doctor.harness_code_inside", lambda _folder: "/p/.venv")
    (check,) = _check_own_place()
    assert check.status == "optional"
    assert "/p/.venv" in check.detail
