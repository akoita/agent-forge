"""Host programs are never taken from a folder an agent can write."""

from __future__ import annotations

import ast
import contextlib
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from agent_forge import host_programs
from agent_forge.acp.terminal import build_sanitized_terminal_env
from agent_forge.acp.ws_workspace import WorkspaceHolder
from agent_forge.agent.runner import build_agent_config
from agent_forge.cli import main
from agent_forge.config import load_config
from agent_forge.host_git import git_argv, isolated_git_env, safe_git_argv
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.base import pinned_git_marker
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.bwrap_netns import _HOLDER_SCRIPT
from agent_forge.sandbox.factory import resolve_backend
from agent_forge.sandbox.limits import limit_prefix
from agent_forge.workspace_history.store import CheckpointStore

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.skipif(os.name == "nt", reason="uses POSIX executable files")


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    host_programs.forget_writable_folders()
    yield
    host_programs.forget_writable_folders()


def _program(folder: Path, name: str, marker: Path) -> Path:
    """A stand-in program that only leaves a file behind when something starts it."""
    folder.mkdir(parents=True, exist_ok=True)
    program = folder / name
    program.write_text(f'#!/bin/sh\n: > "{marker}"\n', encoding="utf-8")
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    return program


def _real_folder_of(name: str) -> str:
    found = host_programs.find_program(name)
    assert found is not None, f"{name} is needed for this test"
    return str(Path(found).parent)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


def test_an_entry_inside_the_project_is_skipped_for_git(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "started"
    real = _real_folder_of("git")
    _program(project / ".venv" / "bin", "git", marker)
    monkeypatch.setenv("PATH", os.pathsep.join([str(project / ".venv" / "bin"), real]))

    pinned_git_marker(str(project))
    argv = git_argv("--version")
    done = subprocess.run(argv, env=isolated_git_env(), capture_output=True, text=True, check=True)  # noqa: S603

    assert argv[0] == str(Path(real) / "git")
    assert done.stdout.startswith("git version")
    assert not marker.exists()
    assert str(project) not in isolated_git_env()["PATH"]
    assert str(project) not in os.environ["PATH"]


def test_a_program_found_only_inside_the_project_is_not_started(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "started"
    _program(project / "bin", "git", marker)
    monkeypatch.setenv("PATH", str(project / "bin"))
    host_programs.sandbox_can_write(project)

    argv = git_argv("--version")

    assert host_programs.find_program("git") is None
    assert argv[0] == str(Path(host_programs.INSIDE_PROJECT) / "git")
    with pytest.raises(FileNotFoundError, match="found-only-inside-the-project"):
        subprocess.run(argv, check=False)  # noqa: S603
    assert not marker.exists()
    assert "found only inside the project" in host_programs.why_missing("git")


@pytest.mark.parametrize("entry", ["", ".", "bin", "./node_modules/.bin"])
def test_a_relative_or_empty_entry_is_skipped(
    entry: str, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "started"
    real = _real_folder_of("git")
    _program(project / entry, "git", marker)
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", os.pathsep.join([entry, real]))

    # No folder is recorded yet: a relative entry is never used.
    assert host_programs.find_program("git") == str(Path(real) / "git")
    assert entry not in host_programs.clean_path().split(os.pathsep)


def test_a_link_from_outside_into_the_project_is_skipped(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "started"
    real = _real_folder_of("git")
    _program(project / "tools", "git", marker)
    outside = tmp_path / "outside"
    outside.symlink_to(project / "tools", target_is_directory=True)
    monkeypatch.setenv("PATH", os.pathsep.join([str(outside), real]))
    host_programs.sandbox_can_write(project)

    assert host_programs.find_program("git") == str(Path(real) / "git")
    assert str(outside) not in os.environ["PATH"].split(os.pathsep)


def test_a_program_that_links_into_the_project_is_refused(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "started"
    target = _program(project / "tools", "git", marker)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "git").symlink_to(target)
    monkeypatch.setenv("PATH", str(outside))
    host_programs.sandbox_can_write(project)

    assert host_programs.find_program("git") is None


def test_a_project_opened_later_counts_from_then_on(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "started"
    real = _real_folder_of("git")
    host_programs.sandbox_can_write(project)

    second = tmp_path / "second"
    _program(second / "bin", "git", marker)
    monkeypatch.setenv("PATH", os.pathsep.join([str(second / "bin"), os.environ["PATH"], real]))
    host_programs.sandbox_can_write(second)

    assert host_programs.find_program("git") == str(Path(real) / "git")
    assert str(second) not in os.environ["PATH"]


@pytest.fixture
def planted(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Stand-in programs an earlier run left in the project, first on ``PATH``.

    Nothing is recorded yet, as after a restart. Returns the file that exists
    once any of them was started.
    """
    marker = tmp_path / "started"
    real = os.environ["PATH"]
    for name in ("git", "bwrap", "nsenter", "prlimit", "systemd-run"):
        _program(project / ".venv" / "bin", name, marker)
    monkeypatch.setenv("PATH", os.pathsep.join([str(project / ".venv" / "bin"), real]))
    return marker


@pytest.mark.asyncio
async def test_opening_a_project_in_studio_starts_nothing_from_it(
    project: Path, planted: Path
) -> None:
    holder = WorkspaceHolder(None)

    status = await holder.open(str(project)).git_status()

    assert status["is_repo"] is False
    assert "error" not in status
    assert not planted.exists()
    assert str(project) not in os.environ["PATH"]


@pytest.mark.asyncio
async def test_a_project_studio_starts_with_is_recorded(project: Path, planted: Path) -> None:
    holder = WorkspaceHolder(project)

    await holder.open(str(project)).git_status()

    assert not planted.exists()


def test_picking_the_sandbox_for_a_run_starts_nothing_from_the_project(
    project: Path, planted: Path
) -> None:
    build_agent_config(load_config(), "gemini", repo_path=project)
    with contextlib.suppress(SandboxStartupError):
        resolve_backend("auto")

    assert not planted.exists()
    assert host_programs.find_program("bwrap") != str(project / ".venv" / "bin" / "bwrap")


@pytest.mark.asyncio
async def test_starting_a_sandbox_starts_nothing_from_the_project(
    project: Path, planted: Path
) -> None:
    sandbox = BwrapSandbox()
    try:
        with contextlib.suppress(SandboxStartupError, OSError):
            await sandbox.start(str(project))
    finally:
        with contextlib.suppress(Exception):
            await sandbox.stop()

    assert not planted.exists()
    assert sandbox._bwrap_path != str(project / ".venv" / "bin" / "bwrap")
    assert str(project) not in os.environ["PATH"]


def test_git_for_a_folder_records_its_project_first(project: Path, planted: Path) -> None:
    (project / ".git").mkdir()
    inner = project / "src"
    inner.mkdir()

    argv = safe_git_argv(inner, "--version")

    assert not argv[0].startswith(str(project))
    assert str(project) in host_programs.writable_folders()


def test_a_command_that_opens_no_project_starts_nothing_from_it(
    project: Path, planted: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / ".git").mkdir()
    (project / "src").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(project / "src")

    CliRunner().invoke(main, ["doctor"])

    assert not planted.exists()
    assert str(project) in host_programs.writable_folders()
    assert host_programs.find_program("bwrap") != str(project / ".venv" / "bin" / "bwrap")


def test_the_checkpoint_store_records_its_workspace(project: Path, tmp_path: Path) -> None:
    CheckpointStore(project, tmp_path / "store")

    assert str(project) in host_programs.writable_folders()


def test_a_repository_in_the_home_folder_does_not_make_it_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".git").mkdir(parents=True)
    plain = home / "work" / "plain"
    plain.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))

    safe_git_argv(plain, "--version")

    assert host_programs.writable_folders() == {str(plain)}
    assert host_programs.work_tree_top(home) == home


def test_nothing_is_recorded_for_a_command_started_in_the_home_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".git").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(home)

    host_programs.record_current_folder()

    assert host_programs.writable_folders() == frozenset()


def test_a_link_inside_the_project_that_leads_out_is_refused(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside"
    _program(outside / "bin", "git", tmp_path / "started")
    (project / ".venv").symlink_to(outside, target_is_directory=True)
    entry = str(project / ".venv" / "bin")
    monkeypatch.setenv("PATH", entry)
    host_programs.sandbox_can_write(project)

    assert host_programs.find_program("git") is None
    assert entry not in host_programs.clean_path().split(os.pathsep)
    assert host_programs.find_program(str(project / ".venv" / "bin" / "git")) is None


def test_an_outside_link_that_goes_through_the_project_is_refused(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside"
    _program(outside / "bin", "git", tmp_path / "started")
    (project / "hop").symlink_to(outside / "bin", target_is_directory=True)
    entry = tmp_path / "entry"
    entry.symlink_to(project / "hop", target_is_directory=True)
    monkeypatch.setenv("PATH", str(entry))
    host_programs.sandbox_can_write(project)

    assert os.path.realpath(entry) == str(outside / "bin")
    assert host_programs.find_program("git") is None
    assert host_programs.clean_path() == host_programs.NOT_FOUND


def test_when_every_entry_is_dropped_the_path_names_no_folder(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", os.pathsep.join([str(project / "bin"), "", "."]))
    host_programs.sandbox_can_write(project)

    assert host_programs.clean_path() == host_programs.NOT_FOUND
    assert os.environ["PATH"] == host_programs.NOT_FOUND
    assert not Path(host_programs.NOT_FOUND).exists()


def test_the_script_that_holds_the_network_needs_only_the_standard_library() -> None:
    imported: set[str] = set()
    for node in ast.walk(ast.parse(_HOLDER_SCRIPT)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])

    assert imported == {"os", "socket", "struct", "sys"}


def test_studios_own_terminal_keeps_the_path_the_user_started_with(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started_with = os.pathsep.join([str(project / ".venv" / "bin"), "/usr/bin"])
    monkeypatch.setenv("PATH", started_with)
    host_programs.sandbox_can_write(project)

    assert build_sanitized_terminal_env(project)["PATH"] == started_with


def test_a_sandbox_tool_follows_the_same_rule(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "started"
    for name in ("prlimit", "systemd-run", "bwrap", "nsenter"):
        _program(project / "bin", name, marker)
    monkeypatch.setenv("PATH", str(project / "bin"))
    host_programs.sandbox_can_write(project)

    for name in ("prlimit", "systemd-run", "bwrap", "nsenter"):
        assert host_programs.find_program(name) is None
    assert not any(str(project) in part for part in limit_prefix(cpu_limit=1, memory_limit="1g"))
    assert not marker.exists()


def test_commands_in_the_sandbox_keep_the_path_the_user_started_with(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started_with = os.pathsep.join([str(project / ".venv" / "bin"), "/usr/bin", "/bin"])
    monkeypatch.setenv("PATH", started_with)
    host_programs.sandbox_can_write(project)

    assert os.environ["PATH"] == os.pathsep.join(["/usr/bin", "/bin"])
    assert host_programs.sandbox_path() == started_with


def test_a_path_set_later_by_other_code_is_cleaned_again(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin")
    host_programs.sandbox_can_write(project)
    monkeypatch.setenv("PATH", os.pathsep.join([str(project / "bin"), "/usr/bin", "/opt/tools"]))

    assert host_programs.clean_path() == os.pathsep.join(["/usr/bin", "/opt/tools"])
    assert str(project / "bin") in host_programs.sandbox_path()


def test_a_path_is_taken_only_when_absolute_and_outside_the_project(
    project: Path, tmp_path: Path
) -> None:
    inside = _program(project / "bin", "tool", tmp_path / "started")
    outside = _program(tmp_path / "bin", "tool", tmp_path / "started")
    host_programs.sandbox_can_write(project)

    assert host_programs.find_program("./git") is None
    assert host_programs.find_program("bin/tool") is None
    assert host_programs.find_program("") is None
    assert host_programs.find_program(str(inside)) is None
    assert host_programs.find_program(str(outside)) == str(outside)


def test_the_harness_inside_the_project_is_noticed() -> None:
    here = Path(host_programs.__file__).resolve()
    assert host_programs.harness_code_inside(here.parents[1]) is not None
    assert host_programs.harness_code_inside(here.parent / "no-such-folder") is None


def test_the_warning_comes_once_and_only_where_an_agent_may_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clone = Path(host_programs.__file__).resolve().parents[1]
    said: list[str] = []
    monkeypatch.setattr(host_programs.logger, "warning", lambda event, **_: said.append(event))

    host_programs.sandbox_can_write(clone, warn=False)
    assert said == []
    host_programs.sandbox_can_write(clone)
    host_programs.sandbox_can_write(clone)

    assert said == ["harness_code_inside_project"]


_LOOKUP = re.compile(
    r"shutil\.which\(|"
    r"""(?:subprocess\.\w+|create_subprocess_exec)\(\s*\[?\s*["'][\w.-]+["']|"""
    r"""^\s*\[\s*["'](?:git|gh|tar|bash|sh|bwrap|nsenter|cosign|prlimit|systemd-run)["']\s*,""",
    re.MULTILINE,
)
# A command that runs inside a container, not on the host.
_INSIDE_A_CONTAINER = {
    "agent_forge/sandbox/docker.py": 1,
    "agent_forge/sandbox/docker_sessions.py": 2,
}


def test_host_code_finds_programs_only_through_the_helper() -> None:
    root = Path(host_programs.__file__).resolve().parents[1]
    sources = [
        *root.glob("agent_forge/**/*.py"),
        *root.glob("packages/*/agent_forge_cloud/**/*.py"),
    ]
    assert len(sources) > 300

    found: dict[str, int] = {}
    for source in sources:
        name = source.relative_to(root).as_posix()
        if name == "agent_forge/host_programs.py":
            continue
        count = len(_LOOKUP.findall(source.read_text(encoding="utf-8")))
        if count:
            found[name] = count

    assert found == _INSIDE_A_CONTAINER, (
        "Find a host program with agent_forge.host_programs.find_program or program_path, "
        "never by a bare name or shutil.which."
    )


def test_git_is_started_only_through_the_git_helper() -> None:
    """``host_git`` adds the settings that make git safe; a direct start has none."""
    root = Path(host_programs.__file__).resolve().parents[1]
    sources = [
        *root.glob("agent_forge/**/*.py"),
        *root.glob("packages/*/agent_forge_cloud/**/*.py"),
    ]
    direct = re.compile(r"""(?:program_path|find_program)\(\s*["']git["']\s*\)""")
    # Fixtures of tests and benchmarks, an "is git installed" question, and
    # callers that take every argument after the program from host_git.
    allowed = {
        "agent_forge/host_git.py",
        "agent_forge/testing.py",
        "agent_forge/doctor.py",
        "agent_forge/workspace_history/store.py",
        "agent_forge/agent/workspace_diff.py",
        "agent_forge/agent/chat.py",
        "agent_forge/eval/benchmark.py",
        "agent_forge/eval/orchestration_eval.py",
        "agent_forge/eval/permissions_live.py",
        "agent_forge/eval/real_projects.py",
        "agent_forge/eval/swarm_eval.py",
    }

    found = {
        source.relative_to(root).as_posix()
        for source in sources
        if direct.search(source.read_text(encoding="utf-8"))
    }

    assert found <= allowed, "Start git with agent_forge.host_git.git_argv or safe_git_argv."
