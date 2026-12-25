"""ForgeSandbox: the bwrap sandbox's decisions with the Rust launcher (RFC-016)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from agent_forge.host_programs import sandbox_can_write
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox import forge, live_workspaces, preflight
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.bwrap import Launch
from agent_forge.sandbox.launch_spec import LaunchSpec, Mount


def _binary(tmp_path: Path) -> str:
    path = tmp_path / "forge-sandbox"
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_binary_from_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    binary = _binary(tmp_path)
    monkeypatch.setenv(forge.BINARY_ENV, binary)
    assert forge.forge_sandbox_path() == binary
    monkeypatch.setenv(forge.BINARY_ENV, str(tmp_path / "missing"))
    assert forge.forge_sandbox_path() is None


def test_a_binary_on_path_alone_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _binary(tmp_path)
    monkeypatch.delenv(forge.BINARY_ENV, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(forge, "BUNDLED_BINARY", tmp_path / "bundled" / "forge-sandbox")
    assert forge.forge_sandbox_path() is None


@pytest.mark.asyncio
async def test_start_refuses_without_the_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(forge.BINARY_ENV, str(tmp_path / "missing"))
    monkeypatch.setattr("platform.system", lambda: "Linux")
    with pytest.raises(SandboxStartupError, match="forge-sandbox is not installed"):
        await forge.ForgeSandbox().start(str(tmp_path), SandboxConfig(backend="bwrap"))


def test_holder_runs_the_binary() -> None:
    holder = forge.ForgeNamespaceHolder("/opt/forge-sandbox")
    assert holder._argv(7) == ["/opt/forge-sandbox", "holder", "--control-fd", "7"]


def test_launch_passes_spec_and_seccomp_on_descriptors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _binary(tmp_path)
    monkeypatch.setenv(forge.BINARY_ENV, binary)
    sandbox = forge.ForgeSandbox()
    sandbox._forge_path = forge.forge_sandbox_path()  # start looks it up
    sandbox._seccomp = b"\x06\x00\x00\x00\x00\x00\xff\x7f"
    sandbox._limit_prefix = ["prlimit", "--nproc=256"]
    sandbox._repo_path = str(tmp_path)
    spec = LaunchSpec(
        argv=("/bin/sh",), chdir="/workspace", env={}, mounts=(Mount("tmpfs", "/tmp"),)
    )

    def _spec(_command: str, *, setup: bool = False) -> LaunchSpec:
        assert not setup
        return spec

    monkeypatch.setattr(sandbox, "_launch_spec", _spec)

    launch = sandbox._prepare_launch("true")
    argv, fds = launch.argv, launch.fds
    try:
        assert launch.gate is None
        assert launch.pass_fds == fds
        assert argv == [
            "prlimit", "--nproc=256", binary, "exec",
            "--spec-fd", str(fds[0]), "--seccomp-fd", str(fds[1]),
        ]  # fmt: skip
        assert json.loads(os.read(fds[0], 65536))["mounts"] == [{"kind": "tmpfs", "dest": "/tmp"}]
        assert os.read(fds[1], 64) == sandbox._seccomp
        assert all(os.get_inheritable(fd) for fd in fds)
    finally:
        for fd in fds:
            os.close(fd)


def test_describe_names_the_launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(forge.BINARY_ENV, _binary(tmp_path))
    info = forge.ForgeSandbox().describe()
    assert info["label"] == "OS sandbox (forge-sandbox)"
    assert info["launcher"] == "forge-sandbox"  # the name, never a host path


@pytest.mark.asyncio
async def test_a_launch_without_a_gate_is_admitted_at_once() -> None:
    launch = Launch(["true"], ())
    launch.close_child_ends()
    assert await launch.admission() is None
    launch.abandon()


@pytest.mark.asyncio
async def test_start_refuses_a_disk_that_ignores_case_before_anything_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Rust path has the default sandbox's disk check, ahead of its own tools."""
    monkeypatch.setenv(forge.BINARY_ENV, _binary(tmp_path))
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("agent_forge.host_git.disk_ignores_case", lambda _root: True)
    sandbox = forge.ForgeSandbox()
    started: list[str] = []
    monkeypatch.setattr(sandbox, "_check_launcher_tools", lambda: started.append("tools"))
    monkeypatch.setattr(sandbox, "_new_holder", lambda: started.append("holder"))
    config = SandboxConfig(backend="bwrap", setup_command="touch setup-ran")
    with pytest.raises(SandboxStartupError, match="Move the project"):
        await sandbox.start(str(tmp_path), config)
    assert started == []
    assert not (tmp_path / "setup-ran").exists()


def _sandbox_on(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, *extra: Mount
) -> forge.ForgeSandbox:
    """A sandbox on *workspace* whose launches mount it, a system folder and *extra*."""
    monkeypatch.setenv(forge.BINARY_ENV, _binary(workspace.parent))
    sandbox = forge.ForgeSandbox()
    sandbox._forge_path = forge.forge_sandbox_path()  # start looks it up
    sandbox._seccomp = b"\x06\x00\x00\x00\x00\x00\xff\x7f"
    sandbox._repo_path = str(workspace)
    spec = LaunchSpec(
        argv=("/bin/sh",),
        chdir="/workspace",
        env={},
        mounts=(
            Mount("ro_bind", "/usr", "/usr"),
            Mount("bind", "/workspace", str(workspace)),
            Mount("ro_bind", "/workspace/.vscode", str(workspace / ".vscode")),
            *extra,
        ),
    )
    monkeypatch.setattr(sandbox, "_launch_spec", lambda _command, **_: spec)
    return sandbox


def _mounts_of(launch: Launch) -> list[dict[str, object]]:
    try:
        return list(json.loads(os.read(launch.fds[0], 65536))["mounts"])
    finally:
        for fd in launch.fds:
            os.close(fd)


def test_a_launch_names_the_workspace_folder_it_started_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launcher gets each outside source's identity; the workspace's is taken once."""
    workspace = tmp_path / "project"
    workspace.mkdir()
    found = workspace.stat()
    sandbox = _sandbox_on(workspace, monkeypatch)

    mounts = _mounts_of(sandbox._prepare_launch("true"))
    usr = os.stat("/usr")
    assert [m.get("source_id") for m in mounts] == [
        [usr.st_dev, usr.st_ino],
        [found.st_dev, found.st_ino],
        None,  # inside the workspace: the launcher opens it from the workspace's handle
    ]

    # Another folder takes the name: later launches still name the first one.
    workspace.rename(tmp_path / "moved")
    workspace.mkdir()
    mounts = _mounts_of(sandbox._prepare_launch("true"))
    assert mounts[1]["source_id"] == [found.st_dev, found.st_ino]


@pytest.mark.parametrize("where", ["parent", "home of a source"])
def test_a_launch_is_refused_while_a_sandbox_runs_on_a_folder_above(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    workspace = tmp_path / "outer" / "project"
    cache = tmp_path / "caches" / "one"
    workspace.mkdir(parents=True)
    cache.mkdir(parents=True)
    sandbox = _sandbox_on(workspace, monkeypatch, Mount("bind", "/cache", str(cache)))
    other = tmp_path / "outer" if where == "parent" else tmp_path / "caches"

    token = live_workspaces.register(str(other))
    with pytest.raises(OSError, match="Another sandbox is running on a folder that contains"):
        sandbox._prepare_launch("true")

    live_workspaces.unregister(token)
    assert len(_mounts_of(sandbox._prepare_launch("true"))) == 4


def test_sandboxes_on_the_same_folder_or_beside_it_do_not_refuse_a_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "project"
    (workspace / "sub").mkdir(parents=True)
    (tmp_path / "sibling").mkdir()
    sandbox = _sandbox_on(workspace, monkeypatch)
    for folder in (workspace, workspace / "sub", tmp_path / "sibling"):
        live_workspaces.register(str(folder))
    assert len(_mounts_of(sandbox._prepare_launch("true"))) == 3


def test_a_thread_launches_while_a_sandbox_runs_on_its_main_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The main project's sandbox holds its ``.git`` as a mount and cannot rename it."""
    main = tmp_path / "main"
    private = main / ".git" / "worktrees" / "thread"
    private.mkdir(parents=True)
    (private / "commondir").write_text("../..\n", encoding="utf-8")
    workspace = tmp_path / "threads" / "thread"
    workspace.mkdir(parents=True)
    (workspace / ".git").write_text(f"gitdir: {private}\n", encoding="utf-8")
    git_dir = str(main / ".git")
    sandbox = _sandbox_on(workspace, monkeypatch, Mount("ro_bind", git_dir, git_dir))

    live_workspaces.register(str(main))
    assert len(_mounts_of(sandbox._prepare_launch("true"))) == 4

    live_workspaces.register(str(tmp_path))
    with pytest.raises(OSError, match="Another sandbox is running"):
        sandbox._prepare_launch("true")


def test_a_launch_is_refused_when_the_record_of_sandboxes_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    sandbox = _sandbox_on(workspace, monkeypatch)
    live_workspaces.records_dir().parent.mkdir(parents=True, exist_ok=True)
    live_workspaces.records_dir().write_text("not a folder")
    with pytest.raises(forge.LaunchRefusedError, match="record of running sandboxes"):
        sandbox._prepare_launch("true")


@pytest.mark.asyncio
async def test_an_unreadable_record_or_a_missing_folder_ends_a_command_with_the_refusal_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    sandbox = _sandbox_on(workspace, monkeypatch)
    workspace.rmdir()
    result = await sandbox._run_command("true", timeout_seconds=5)
    assert result.exit_code == 125
    assert "project cannot be read (No such file or directory)" in result.stderr

    workspace.mkdir()
    live_workspaces.records_dir().parent.mkdir(parents=True, exist_ok=True)
    live_workspaces.records_dir().write_text("not a folder")
    result = await sandbox._run_command("true", timeout_seconds=5)
    assert result.exit_code == 125
    assert "record of running sandboxes" in result.stderr


def test_a_source_name_that_already_leads_elsewhere_is_judged_by_its_name_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link put in place by a sandbox above the name leads out of that sandbox's folder."""
    workspace = tmp_path / "project"
    shared = tmp_path / "shared"
    elsewhere = tmp_path / "elsewhere" / "cache"
    workspace.mkdir()
    shared.mkdir()
    elsewhere.mkdir(parents=True)
    (shared / "cache").symlink_to(elsewhere)
    sandbox = _sandbox_on(workspace, monkeypatch, Mount("bind", "/cache", str(shared / "cache")))

    token = live_workspaces.register(str(shared))
    with pytest.raises(forge.LaunchRefusedError, match="Another sandbox is running"):
        sandbox._prepare_launch("true")
    live_workspaces.unregister(token)

    # Nothing is remembered: the name is read again on each launch.
    assert len(_mounts_of(sandbox._prepare_launch("true"))) == 4
    live_workspaces.register(str(tmp_path / "elsewhere"))
    with pytest.raises(forge.LaunchRefusedError, match="Another sandbox is running"):
        sandbox._prepare_launch("true")


def test_a_thread_whose_main_project_is_reached_through_a_link_still_launches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both forms of the main ``.git`` path keep the exception for the main project."""
    real_main = tmp_path / "disk" / "main"
    private = real_main / ".git" / "worktrees" / "thread"
    private.mkdir(parents=True)
    (private / "commondir").write_text("../..\n", encoding="utf-8")
    (tmp_path / "main").symlink_to(real_main)
    named_git = str(tmp_path / "main" / ".git")
    workspace = tmp_path / "threads" / "thread"
    workspace.mkdir(parents=True)
    (workspace / ".git").write_text(f"gitdir: {named_git}/worktrees/thread\n", encoding="utf-8")
    sandbox = _sandbox_on(workspace, monkeypatch, Mount("ro_bind", named_git, named_git))

    live_workspaces.register(str(real_main))
    assert len(_mounts_of(sandbox._prepare_launch("true"))) == 4

    live_workspaces.register(str(tmp_path / "disk"))
    with pytest.raises(forge.LaunchRefusedError, match="Another sandbox is running"):
        sandbox._prepare_launch("true")


@pytest.mark.asyncio
async def test_a_refused_launch_ends_a_command_with_the_refusal_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "outer" / "project"
    workspace.mkdir(parents=True)
    sandbox = _sandbox_on(workspace, monkeypatch)
    live_workspaces.register(str(tmp_path / "outer"))
    result = await sandbox._run_command("true", timeout_seconds=5)
    assert result.exit_code == 125
    assert "Another sandbox is running" in result.stderr


@pytest.mark.asyncio
async def test_a_file_error_while_the_first_launch_is_prepared_stops_the_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start that fails after the sandbox is up leaves no record of it."""
    workspace = tmp_path / "project"
    workspace.mkdir()
    sandbox = _sandbox_on(workspace, monkeypatch)

    async def _started(self: forge.ForgeSandbox, repo_path: str, _config: object = None) -> None:
        self._repo_path = repo_path
        self._live_token = live_workspaces.register(repo_path)

    def _no_space(_command: str, **_: object) -> LaunchSpec:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(forge.BwrapSandbox, "start", _started)
    monkeypatch.setattr(sandbox, "_launch_spec", _no_space)
    with pytest.raises(SandboxStartupError, match="No space left"):
        await sandbox.start(str(workspace), SandboxConfig(backend="bwrap"))
    assert live_workspaces.live_paths(None) == []


def test_a_source_that_cannot_be_read_refuses_the_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    missing = str(tmp_path / "not-there")
    sandbox = _sandbox_on(workspace, monkeypatch, Mount("ro_bind", "/opt/tool", missing))
    with pytest.raises(forge.LaunchRefusedError, match="not-there cannot be read"):
        sandbox._prepare_launch("true")


def test_identities_are_taken_before_the_record_of_sandboxes_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder exchanged while the record is read is not the one the launcher is told of."""
    workspace = tmp_path / "project"
    cache = tmp_path / "cache"
    workspace.mkdir()
    cache.mkdir()
    before = cache.stat()
    sandbox = _sandbox_on(workspace, monkeypatch, Mount("bind", "/cache", str(cache)))

    def _exchange_then_report(_token: str | None) -> list[str]:
        cache.rename(tmp_path / "old-cache")
        cache.mkdir()
        return []

    monkeypatch.setattr(live_workspaces, "live_paths", _exchange_then_report)
    mounts = _mounts_of(sandbox._prepare_launch("true"))
    assert mounts[3]["source_id"] == [before.st_dev, before.st_ino]
    assert [before.st_dev, before.st_ino] != [cache.stat().st_dev, cache.stat().st_ino]


def test_a_workspace_inside_another_writable_bind_keeps_its_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "outer" / "project"
    workspace.mkdir(parents=True)
    found = workspace.stat()
    monkeypatch.setenv(forge.BINARY_ENV, _binary(tmp_path))
    sandbox = forge.ForgeSandbox()
    sandbox._forge_path = forge.forge_sandbox_path()  # start looks it up
    sandbox._seccomp = b"\x06\x00\x00\x00\x00\x00\xff\x7f"
    sandbox._repo_path = str(workspace)
    spec = LaunchSpec(
        argv=("/bin/sh",),
        chdir="/workspace",
        env={},
        mounts=(
            Mount("bind", "/outer", str(tmp_path / "outer")),
            Mount("bind", "/workspace", str(workspace)),
        ),
    )
    monkeypatch.setattr(sandbox, "_launch_spec", lambda _command, **_: spec)
    mounts = _mounts_of(sandbox._prepare_launch("true"))
    assert mounts[1]["source_id"] == [found.st_dev, found.st_ino]


def _refused(folder: Path) -> str:
    """A launcher that leaves a mark when anything runs it."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "forge-sandbox"
    path.write_text(f"#!/bin/sh\ntouch '{folder.parent / 'ran'}'\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


@pytest.mark.parametrize("source", ["variable", "bundled", "link"])
def test_a_launcher_in_a_folder_a_sandbox_can_write_is_refused(
    source: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    binary = _refused(project / "bin")
    if source == "link":
        # The link lies in the project and leads out of it: it can be replaced.
        outside = Path(_refused(tmp_path / "outside"))
        Path(binary).unlink()
        Path(binary).symlink_to(outside)
    if source == "bundled":
        monkeypatch.delenv(forge.BINARY_ENV, raising=False)
        monkeypatch.setattr(forge, "BUNDLED_BINARY", Path(binary))
    else:
        monkeypatch.setenv(forge.BINARY_ENV, binary)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    sandbox_can_write(project)

    assert forge.forge_sandbox_path() is None
    result = preflight.check_forge()
    assert not result.ok
    assert "only inside the project" in result.detail
    assert str(tmp_path) not in result.detail
    assert not list(tmp_path.rglob("ran"))


def test_a_refused_variable_does_not_give_the_bundled_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forge, "BUNDLED_BINARY", Path(_binary(tmp_path)))
    monkeypatch.setenv(forge.BINARY_ENV, _refused(tmp_path / "project"))
    sandbox_can_write(tmp_path / "project")
    assert forge.forge_sandbox_path() is None


@pytest.mark.parametrize("value", ["forge-sandbox", "bin/forge-sandbox", "./forge-sandbox"])
def test_a_launcher_must_be_named_by_a_full_path(
    value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _binary(tmp_path)
    (tmp_path / "bin").mkdir()
    _binary(tmp_path / "bin")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv(forge.BINARY_ENV, value)
    assert forge.forge_sandbox_path() is None
    assert forge.forge_sandbox_missing() == f"{forge.BINARY_ENV} must hold a full path"


@pytest.mark.asyncio
async def test_start_looks_the_launcher_up_with_the_project_on_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    monkeypatch.setenv(forge.BINARY_ENV, _refused(project))
    monkeypatch.setattr("platform.system", lambda: "Linux")
    sandbox = forge.ForgeSandbox()  # the project is not on record yet
    with pytest.raises(SandboxStartupError, match="only inside the project"):
        await sandbox.start(str(project), SandboxConfig(backend="bwrap"))
    assert not list(tmp_path.rglob("ran"))


def _with_git_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[forge.ForgeSandbox, Path, Path]:
    """A sandbox whose launches also show a git folder from outside the workspace."""
    workspace = tmp_path / "project"
    workspace.mkdir()
    git = tmp_path / "private" / "holder" / "0"
    git.mkdir(parents=True)
    mount = Mount("bind", "/workspace/inner/.git", str(git))
    sandbox = _sandbox_on(workspace, monkeypatch, mount)
    sandbox._config = SandboxConfig(backend="bwrap", git_folders={"inner": str(git)})
    return sandbox, workspace, git


def _git_mount(spec: LaunchSpec) -> Mount:
    return next(m for m in spec.mounts if m.dest == "/workspace/inner/.git")


def test_a_git_folder_is_named_by_its_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox, _, git = _with_git_folder(tmp_path, monkeypatch)
    found = git.stat()

    spec = sandbox._pin_sources(sandbox._launch_spec("true"))

    assert _git_mount(spec).source_id == (found.st_dev, found.st_ino)


@pytest.mark.parametrize("replaced", ["itself", "parent"])
def test_a_git_folder_reached_through_a_link_refuses_the_launch(
    replaced: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox, _, git = _with_git_folder(tmp_path, monkeypatch)
    step = git if replaced == "itself" else git.parent
    moved = tmp_path / "moved"
    step.rename(moved)
    step.symlink_to(moved)

    with pytest.raises(forge.LaunchRefusedError, match="without links"):
        sandbox._pin_sources(sandbox._launch_spec("true"))


def test_a_sandbox_above_a_git_folder_refuses_the_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox, _, git = _with_git_folder(tmp_path, monkeypatch)
    token = live_workspaces.register(str(git.parent.parent))
    try:
        with pytest.raises(forge.LaunchRefusedError):
            sandbox._pin_sources(sandbox._launch_spec("true"))
    finally:
        live_workspaces.unregister(token)


def test_nothing_is_taken_to_be_opened_from_inside_a_git_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox, workspace, git = _with_git_folder(tmp_path, monkeypatch)
    (git / "hooks").mkdir()
    spec = LaunchSpec(
        argv=("/bin/sh",),
        chdir="/workspace",
        env={},
        mounts=(
            Mount("bind", "/workspace", str(workspace)),
            Mount("bind", "/workspace/inner/.git", str(git)),
            Mount("ro_bind", "/elsewhere", str(git / "hooks")),
        ),
    )

    assert all(m.source_id for m in sandbox._pin_sources(spec).mounts)
