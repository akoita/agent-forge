"""The check a new container passes before anything runs in it."""

from __future__ import annotations

import asyncio
import os
import stat
import subprocess
import threading
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox import container_mounts, live_workspaces
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.container_mounts import Bind, Identity, Verdict, judge, refusal
from agent_forge.sandbox.docker import DockerSandbox, MountsRefusedError

if TYPE_CHECKING:
    from pathlib import Path

_DIR = stat.S_IFDIR
_FILE = stat.S_IFREG
_GIT_DIR = "/home/u/main/.git/worktrees/app"
_BINDS = [
    Bind("/home/u/app", "/workspace", read_only=False, walk="/home/u/app"),
    Bind("/home/u/app/.vscode", "/workspace/.vscode", read_only=True, walk="/home/u/app/.vscode"),
    Bind(
        "/home/u/app/.git/config",
        "/workspace/.git/config",
        read_only=True,
        walk="/home/u/app/.git/config",
    ),
    Bind(_GIT_DIR, _GIT_DIR, read_only=True, walk=_GIT_DIR),
]
_HOST: dict[str, Identity | None] = {
    "/workspace": Identity(_DIR, 2049, 100),
    "/workspace/.vscode": Identity(_DIR, 2049, 101),
    "/workspace/.git/config": Identity(_FILE, 2049, 102),
    "/home/u/main/.git/worktrees/app": Identity(_DIR, 2049, 103),
}


def _output(
    roots: tuple[str, str, str, str] = (
        "/home/u/app",
        "/home/u/app/.vscode",
        "/home/u/app/.git/config",
        "/home/u/main/.git/worktrees/app",
    ),
    inodes: tuple[int, int, int, int] | None = (100, 101, 102, 103),
    devices: tuple[str, str, str, str] = ("8:1", "8:1", "8:1", "8:1"),
    stat_devices: tuple[int, int, int, int] = (2049, 2049, 2049, 2049),
) -> str:
    lines = ["M 1 0 0:50 / / ro - overlay overlay ro"]
    lines += [
        f"M {10 + i} 1 {devices[i]} {roots[i]} {bind.target} rw - ext4 /dev/sda1 rw"
        for i, bind in enumerate(_BINDS)
    ]
    if inodes is not None:
        modes = ("41ed", "41ed", "81a4", "41ed")
        lines += [f"S {i} {modes[i]} {stat_devices[i]} {inodes[i]}" for i in range(4)]
    return "\n".join(lines) + "\n"


class TestJudge:
    def test_every_bind_as_requested_is_confirmed(self) -> None:
        assert judge(_output(), _BINDS, "/workspace", _HOST).confirmed

    def test_another_folder_at_a_protected_place_is_wrong(self) -> None:
        output = _output(
            roots=("/home/u/app", "/home/u/.ssh", "/home/u/app/.git/config", "/x"),
            inodes=(100, 555, 102, 103),
        )
        verdict = judge(output, _BINDS, "/workspace", _HOST)
        assert verdict.wrong == ("/workspace/.vscode",)

    def test_the_table_alone_decides_when_the_host_cannot_be_compared(self) -> None:
        # A daemon on another machine: the inodes mean nothing here.
        far = _output(inodes=(7, 8, 9, 10))
        verdict = judge(far, _BINDS, "/workspace", _HOST)
        assert not verdict.wrong
        assert not verdict.unknown_inside
        # The worktree's git folder is on the workspace's device at the expected path.
        assert verdict.unknown_outside == ("/workspace",)

        moved = _output(
            roots=(
                "/host_mnt/home/u/app",
                "/host_mnt/home/u/app/.vscode",
                "/host_mnt/home/u/app/.git/config",
                "/host_mnt" + _GIT_DIR,
            ),
            inodes=(7, 8, 9, 10),
        )
        assert judge(moved, _BINDS, "/workspace", _HOST).unknown_outside == ("/workspace",)
        elsewhere = _output(
            roots=(
                "/host_mnt/home/u/app",
                "/host_mnt/home/u/app/.vscode",
                "/host_mnt/home/u/app/.git/config",
                "/host_mnt/home/u/other",
            ),
            inodes=(7, 8, 9, 10),
        )
        assert judge(elsewhere, _BINDS, "/workspace", _HOST).unknown_outside == (
            "/workspace",
            _GIT_DIR,
        )

        swapped = _output(
            roots=("/home/u/app", "/home/u/.ssh", "/home/u/app/.git/config", "/x"),
            inodes=(7, 8, 9, 10),
        )
        assert judge(swapped, _BINDS, "/workspace", _HOST).wrong == ("/workspace/.vscode",)

    @pytest.mark.parametrize(
        ("shown", "inode", "host_known", "wrong", "unknown"),
        [
            ("/tmp/made/0/.git", 104, True, False, False),
            ("/tmp/made/0/.git", 104, False, False, False),
            ("/home/u/app/api/.git", 555, True, True, False),
            ("/home/u/app/api/.git", 555, False, False, True),
        ],
    )
    def test_a_folder_from_outside_shown_inside(
        self, shown: str, inode: int, host_known: bool, wrong: bool, unknown: bool
    ) -> None:
        place = "/workspace/api/.git"
        source = "/tmp/made/0/.git"
        binds = [*_BINDS, Bind(source, place, read_only=False, walk=source, foreign=True)]
        output = _output() if host_known else _output(inodes=(7, 8, 9, 10))
        output += f"M 14 1 8:1 {shown} {place} rw - ext4 /dev/sda1 rw\nS 4 41ed 2049 {inode}\n"
        verdict = judge(output, binds, "/workspace", {**_HOST, place: Identity(_DIR, 2049, 104)})
        assert (place in verdict.wrong, place in verdict.unknown_inside) == (wrong, unknown)

    def test_a_source_that_became_a_link_is_wrong(self, tmp_path: Path) -> None:
        elsewhere, made = tmp_path / "elsewhere", tmp_path / "made"
        elsewhere.mkdir()
        made.symlink_to(elsewhere)
        place = "/workspace/api/.git"
        bind = Bind(str(made), place, read_only=False, walk=str(made), foreign=True)
        there = elsewhere.stat()
        output = _output() + (
            f"M 14 1 8:1 {elsewhere} {place} rw - ext4 /dev/sda1 rw\n"
            f"S 4 41ed {there.st_dev} {there.st_ino}\n"
        )
        host = {**_HOST, **container_mounts.host_identities([bind])}
        assert judge(output, [*_BINDS, bind], "/workspace", host).wrong == (place,)

    def test_an_ordinary_bind_inside_is_still_held_to_the_workspace(self) -> None:
        place = "/workspace/api"
        binds = [*_BINDS, Bind("/x/api", place, read_only=False, walk="/x/api")]
        output = _output(inodes=(7, 8, 9, 10)) + f"M 14 1 8:1 /x/api {place} rw - ext4 /d rw\n"
        assert judge(output, binds, "/workspace", _HOST).wrong == (place,)

    def test_inodes_decide_when_every_bind_is_its_own_device(self) -> None:
        # What gVisor shows: one device and the path "/" for each bind.
        own = {
            "roots": ("/", "/", "/", "/"),
            "devices": ("0:26", "0:35", "0:37", "0:39"),
            "stat_devices": (26, 35, 37, 39),
        }
        assert judge(_output(**own), _BINDS, "/workspace", _HOST).confirmed  # type: ignore[arg-type]
        other = _output(inodes=(100, 101, 999, 103), **own)  # type: ignore[arg-type]
        assert judge(other, _BINDS, "/workspace", _HOST).wrong == ("/workspace/.git/config",)

    def test_the_same_inode_on_another_device_is_wrong_when_devices_agree(self) -> None:
        output = _output(
            roots=("/home/u/app", "/", "/home/u/app/.git/config", "/x"),
            devices=("8:1", "8:2", "8:1", "8:1"),
            stat_devices=(2049, 2050, 2049, 2049),
        )
        assert judge(output, _BINDS, "/workspace", _HOST).wrong == ("/workspace/.vscode",)

    def test_a_file_where_a_folder_was_asked_for_is_wrong(self) -> None:
        output = _output(roots=("/", "/", "/", "/"), devices=("0:1", "0:2", "0:3", "0:4"))
        host = dict(_HOST) | {"/workspace/.vscode": Identity(_FILE, 2049, 101)}
        assert judge(output, _BINDS, "/workspace", host).wrong == ("/workspace/.vscode",)

    def test_a_bind_missing_from_the_table_is_wrong(self) -> None:
        output = "\n".join(
            line for line in _output().splitlines() if " /workspace/.vscode " not in line
        )
        assert "/workspace/.vscode" in judge(output, _BINDS, "/workspace", _HOST).wrong

    def test_no_answer_from_the_probe_leaves_everything_unknown(self) -> None:
        verdict = judge("", _BINDS, "/workspace", _HOST)
        assert not verdict.wrong
        assert verdict.unknown_inside == ("/workspace/.vscode", "/workspace/.git/config")
        assert verdict.unknown_outside == ("/workspace", _GIT_DIR)
        assert not verdict.table_read

    def test_a_link_on_the_hosts_way_is_wrong_where_the_host_can_be_compared(self) -> None:
        own = _output(roots=("/", "/", "/", "/"), devices=("0:1", "0:2", "0:3", "0:4"))
        host = dict(_HOST) | {"/workspace/.vscode": container_mounts.NOTHING}
        assert judge(own, _BINDS, "/workspace", host).wrong == ("/workspace/.vscode",)

    def test_a_platform_without_folder_handles_leaves_the_bind_unknown(self) -> None:
        own = _output(roots=("/", "/", "/", "/"), devices=("0:1", "0:2", "0:3", "0:4"))
        host = dict(_HOST) | {"/workspace/.vscode": None}
        verdict = judge(own, _BINDS, "/workspace", host)
        assert verdict.unknown_inside == ("/workspace/.vscode",)

    def test_a_workspace_the_host_sees_differently_is_unknown(self) -> None:
        host = dict(_HOST) | {"/workspace": Identity(_DIR, 2049, 4242)}
        own = _output(roots=("/", "/", "/", "/"), devices=("0:1", "0:2", "0:3", "0:4"))
        assert "/workspace" in judge(own, _BINDS, "/workspace", host).unknown_outside


class TestRefusal:
    def test_a_wrong_bind_always_refuses(self) -> None:
        verdict = Verdict(("/workspace/.vscode",), (), ())
        for local in (True, False):
            message = refusal(verdict, local_daemon=local, stock_image=True, sharing=[], above=[])
            assert message is not None
            assert "/workspace/.vscode" in message

    def test_a_probe_without_a_table_refuses_everywhere(self) -> None:
        verdict = Verdict((), (), ("/workspace",), table_read=False)
        for local in (True, False):
            assert refusal(verdict, local_daemon=local, stock_image=True, sharing=[], above=[])

    def test_a_local_daemon_refuses_anything_unknown(self) -> None:
        verdict = Verdict((), (), ("/workspace",))
        message = refusal(verdict, local_daemon=True, stock_image=True, sharing=[], above=[])
        assert message is not None
        assert "/workspace" in message

    def test_elsewhere_unknown_binds_start_only_without_another_sandbox(self) -> None:
        inside = Verdict((), ("/workspace/.vscode",), ())

        def decide(sharing: list[str], above: list[str]) -> str | None:
            return refusal(
                inside, local_daemon=False, stock_image=True, sharing=sharing, above=above
            )

        assert decide([], []) is None
        message = decide(["/home/u/app"], [])
        assert message is not None
        assert "/home/u/app" in message

    def test_an_unknown_workspace_only_minds_a_sandbox_above_it(self) -> None:
        outside = Verdict((), (), ("/workspace",))

        def decide(sharing: list[str], above: list[str]) -> str | None:
            return refusal(
                outside, local_daemon=False, stock_image=True, sharing=sharing, above=above
            )

        assert decide(["/home/u/app"], []) is None
        assert decide([], ["/home/u"]) is not None

    def test_a_projects_own_image_is_never_taken_at_its_word(self) -> None:
        confirmed = Verdict((), (), ())
        for local in (True, False):
            assert (
                refusal(confirmed, local_daemon=local, stock_image=False, sharing=[], above=[])
                is None
            )
            message = refusal(
                confirmed, local_daemon=local, stock_image=False, sharing=["/home/u/app"], above=[]
            )
            assert message is not None
            assert "not one Agent Forge ships" in message


class TestHostIdentity:
    def test_it_names_the_object_and_follows_no_link(self, tmp_path: Path) -> None:
        base = tmp_path.resolve()
        (base / "app" / ".git").mkdir(parents=True)
        config = base / "app" / ".git" / "config"
        config.write_text("[core]\n")
        found = container_mounts.host_identity(str(config))
        assert found is not None
        assert found.inode == config.stat().st_ino
        assert found.kind == _FILE

        (base / "elsewhere").mkdir()
        (base / "elsewhere" / "config").write_text("other\n")
        (base / "app" / ".git").rename(base / "app" / "kept")
        (base / "app" / ".git").symlink_to(base / "elsewhere")
        assert container_mounts.host_identity(str(config)) == container_mounts.NOTHING

    def test_a_link_as_the_last_name_is_reported_as_a_link(self, tmp_path: Path) -> None:
        base = tmp_path.resolve()
        (base / "target").mkdir()
        (base / "name").symlink_to(base / "target")
        found = container_mounts.host_identity(str(base / "name"))
        assert found is not None
        assert found.kind == stat.S_IFLNK

    def test_a_missing_name_is_nothing(self, tmp_path: Path) -> None:
        missing = str(tmp_path.resolve() / "nope")
        assert container_mounts.host_identity(missing) == container_mounts.NOTHING
        assert container_mounts.host_identity("relative/path") == container_mounts.NOTHING

    def test_a_workspace_replaced_by_a_link_after_the_start_is_not_followed(
        self, tmp_path: Path
    ) -> None:
        # The path was resolved when the sandbox began to start. A link put there
        # later must not make host and container agree on the link's target.
        base = tmp_path.resolve()
        (base / "app").mkdir()
        (base / "other").mkdir()
        binds = [Bind(str(base / "app"), "/workspace", read_only=False, walk=str(base / "app"))]
        (base / "app").rename(base / "moved")
        (base / "app").symlink_to(base / "other")
        found = container_mounts.host_identities(binds)["/workspace"]
        assert found is not None
        assert found.kind == stat.S_IFLNK
        assert found.inode != (base / "other").stat().st_ino


class TestProbe:
    def test_the_probe_reads_each_mount_point_from_its_parent(self, tmp_path: Path) -> None:
        # Run the same script on this machine: the paths are ordinary folders here.
        (tmp_path / "ws" / ".git").mkdir(parents=True)
        (tmp_path / "ws" / ".git" / "config").write_text("[core]\n")
        (tmp_path / "other").mkdir()
        (tmp_path / "ws" / "link").symlink_to(tmp_path / "other")
        (tmp_path / "other" / "config").write_text("x\n")
        (tmp_path / "ws" / "with space").mkdir()
        binds = [
            Bind("-", str(tmp_path / "ws"), read_only=False),
            Bind("-", str(tmp_path / "ws" / ".git" / "config"), read_only=True),
            Bind("-", str(tmp_path / "ws" / "link" / "config"), read_only=True),
            Bind("-", str(tmp_path / "ws" / "with space"), read_only=True),
        ]
        command = container_mounts.probe_command(binds)
        assert command[:2] == ["/bin/sh", "-c"]
        done = subprocess.run(  # noqa: S603 - fixed script, test paths
            command,
            capture_output=True,
            text=True,
            check=True,
            cwd="/",
            env=container_mounts.PROBE_ENVIRONMENT,
        )
        _, seen = container_mounts._parse(done.stdout)
        assert seen[0].inode == (tmp_path / "ws").stat().st_ino
        assert seen[1].inode == (tmp_path / "ws" / ".git" / "config").stat().st_ino
        # The parent of the third is reached through a link, so it is not answered.
        assert 2 not in seen
        assert seen[3].inode == (tmp_path / "ws" / "with space").stat().st_ino

    def test_the_table_keeps_its_escapes_through_the_shell(self) -> None:
        # The kernel writes a space in a path as \\040. The shell must not undo that:
        # a project in "My Project" would otherwise show no mount at /workspace.
        line = "36 35 8:1 /home/u/My\\040Project /workspace rw - ext4 /dev/sda1 rw"
        script = container_mounts._PROBE_HEAD.split("\n", 1)[0].replace(
            "/proc/self/mountinfo", "/dev/stdin"
        )
        done = subprocess.run(  # noqa: S603 - fixed script
            ["/bin/sh", "-c", script], input=line + "\n", capture_output=True, text=True, check=True
        )
        table, _ = container_mounts._parse(done.stdout)
        assert [(m.root, m.mount_point) for m in table] == [("/home/u/My Project", "/workspace")]

    def test_names_cannot_break_out_of_the_script(self) -> None:
        command = container_mounts.probe_command([Bind("-", "/w/a'; touch /x; '", read_only=True)])
        assert "'\"'\"'" in command[2]


class TestLiveWorkspaces:
    def test_a_running_sandbox_is_seen_until_it_is_forgotten(self, tmp_path: Path) -> None:
        repo = str(tmp_path.resolve() / "app")
        first = live_workspaces.register(repo)
        mine = live_workspaces.register(repo)
        assert live_workspaces.live_paths(mine) == [repo]
        live_workspaces.unregister(first)
        assert live_workspaces.live_paths(mine) == []

    def test_sharing_and_above(self) -> None:
        live = ["/home/u/app", "/home/u"]
        assert live_workspaces.sharing(live, "/home/u/app/sub") == live
        assert live_workspaces.sharing(live, "/home/u/apple") == ["/home/u"]
        assert live_workspaces.above(live, ["/home/u/app"]) == ["/home/u"]
        assert live_workspaces.above(["/home/u/app"], ["/home/u/app"]) == []

    def test_a_record_of_a_dead_process_is_dropped(self, tmp_path: Path) -> None:
        token = live_workspaces.register(str(tmp_path))
        with patch("agent_forge.sandbox.live_workspaces.owner_is_gone", return_value=True):
            assert live_workspaces.live_paths(None) == []
        assert not (live_workspaces.records_dir() / f"{token}.json").exists()

    def test_no_records_folder_means_nobody_but_an_unreadable_one_is_an_error(
        self, tmp_path: Path
    ) -> None:
        assert live_workspaces.live_paths(None) == []
        live_workspaces.records_dir().parent.mkdir(parents=True, exist_ok=True)
        live_workspaces.records_dir().write_text("not a folder")
        with pytest.raises(OSError, match="Not a directory"):
            live_workspaces.live_paths(None)


def _table_for(repo: Path, extra: str = "") -> str:
    place = repo.stat()
    return (
        f"M 1 0 8:1 {repo} /workspace rw - ext4 d rw\n{extra}"
        f"S 0 41ed {place.st_dev} {place.st_ino}\n"
    )


def _client_with(container: MagicMock, *, system: str = "Ubuntu 24.04") -> MagicMock:
    client = MagicMock()
    client.containers.run.return_value = container
    client.containers.list.return_value = []
    client.api.base_url = "http+docker://localhost"
    client.info.return_value = {"OperatingSystem": system, "NCPU": 8}
    answer = container.exec_run.return_value

    def _with_user_database(*_args: object, **_kwargs: object) -> MagicMock:
        """Add the generated user database, mounted as requested, to the printed table."""
        printed = answer.output[0].decode()
        if not printed.startswith("M "):
            return answer
        mounts = client.containers.run.call_args.kwargs["mounts"]
        (source,) = [m["Source"] for m in mounts if m["Target"] == "/etc/passwd"]
        line = f"M 99 1 8:1 {os.path.realpath(source)} /etc/passwd ro - ext4 d ro\n"
        return MagicMock(exit_code=0, output=((line + printed).encode(), b""))

    container.exec_run.side_effect = _with_user_database
    return client


def _container_answering(output: str) -> MagicMock:
    container = MagicMock()
    container.id = "c0ffee"
    container.exec_run.return_value = MagicMock(exit_code=0, output=(output.encode(), b""))
    return container


@pytest.mark.usefixtures("real_mount_check")
class TestDockerStart:
    @pytest.mark.asyncio
    async def test_a_confirmed_start_runs_and_says_nothing_special(self, tmp_path: Path) -> None:
        repo = tmp_path.resolve()
        client = _client_with(_container_answering(_table_for(repo)))
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(str(repo))
            assert "mounts" not in sandbox.describe()
            await sandbox.stop()

    @pytest.mark.asyncio
    async def test_a_wrong_mount_stops_the_container_and_is_not_retried(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path.resolve()
        (repo / ".vscode").mkdir()
        device = repo.stat().st_dev
        extra = f"M 2 1 8:1 /elsewhere /workspace/.vscode ro - ext4 d ro\nS 1 41ed {device} 1\n"
        container = _container_answering(_table_for(repo, extra))
        client = _client_with(container)
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            with pytest.raises(MountsRefusedError, match=r"/workspace/\.vscode"):
                await sandbox.start(str(repo))
        assert client.containers.run.call_count == 1
        container.stop.assert_called_once()
        assert sandbox._container is None
        assert live_workspaces.live_paths(None) == []

    @pytest.mark.asyncio
    async def test_a_user_database_that_is_not_the_one_written_is_refused(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path.resolve()
        container = _container_answering("")
        client = _client_with(container)
        other = "M 9 1 8:1 /elsewhere /etc/passwd ro - ext4 d ro\n"
        container.exec_run.side_effect = None
        container.exec_run.return_value = MagicMock(
            exit_code=0, output=(_table_for(repo, other).encode(), b"")
        )
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            with pytest.raises(MountsRefusedError, match="/etc/passwd"):
                await DockerSandbox().start(str(repo))
        container.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_the_probe_and_the_keep_alive_avoid_what_the_project_wrote(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path.resolve()
        container = _container_answering(_table_for(repo))
        client = _client_with(container)
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(str(repo))
            probe = container.exec_run.call_args_list[0]
            assert probe.args[0][0] == "/bin/sh"
            assert probe.kwargs["workdir"] == "/"
            assert probe.kwargs["environment"]["PATH"] == "/usr/bin:/bin"
            for name in ("LD_PRELOAD", "LD_AUDIT", "LD_LIBRARY_PATH", "BASH_ENV"):
                assert probe.kwargs["environment"][name] == ""
            command = client.containers.run.call_args[1]["command"]
            assert command[0] == "/bin/sh"
            assert "/bin/sleep" in command[2]
            await sandbox.stop()

    @pytest.mark.asyncio
    async def test_a_probe_that_answers_nothing_refuses(self, tmp_path: Path) -> None:
        container = _container_answering("")
        client = _client_with(container, system="Docker Desktop")
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            with pytest.raises(MountsRefusedError, match="could not read"):
                await DockerSandbox().start(str(tmp_path))
        container.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_local_daemon_refuses_a_workspace_it_cannot_confirm(
        self, tmp_path: Path
    ) -> None:
        output = "M 1 0 8:1 /p /workspace rw - ext4 d rw\nS 0 41ed 1 1\n"
        client = _client_with(_container_answering(output))
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            with pytest.raises(MountsRefusedError, match="could not confirm"):
                await DockerSandbox().start(str(tmp_path))

    @pytest.mark.asyncio
    async def test_docker_desktop_starts_unconfirmed_and_says_so(self, tmp_path: Path) -> None:
        output = "M 1 0 8:1 /p /workspace rw - ext4 d rw\nS 0 41ed 1 1\n"
        client = _client_with(_container_answering(output), system="Docker Desktop")
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(str(tmp_path))
            shown = sandbox.describe()
            assert shown["mounts"] == "unconfirmed"
            assert "not confirmed" in shown["label"]
            await sandbox.stop()

    @pytest.mark.asyncio
    async def test_docker_desktop_refuses_while_a_sandbox_runs_on_a_parent_folder(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path.resolve() / "outer" / "inner"
        repo.mkdir(parents=True)
        output = "M 1 0 8:1 /p /workspace rw - ext4 d rw\nS 0 41ed 1 1\n"
        client = _client_with(_container_answering(output), system="Docker Desktop")
        token = live_workspaces.register(str(repo.parent))
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            with pytest.raises(MountsRefusedError, match="another sandbox"):
                await DockerSandbox().start(str(repo))

            # A sandbox that stops after the container was created still counts.
            def stop_then_list(**_: object) -> list[object]:
                live_workspaces.unregister(token)
                return []

            token = live_workspaces.register(str(repo.parent))
            calls = iter([[], stop_then_list])
            client.containers.list.side_effect = lambda **kw: (
                step(**kw) if callable(step := next(calls)) else step
            )
            with pytest.raises(MountsRefusedError, match="another sandbox"):
                await DockerSandbox().start(str(repo))

    @pytest.mark.asyncio
    async def test_a_container_of_a_dead_owner_on_the_folder_counts(self, tmp_path: Path) -> None:
        repo = tmp_path.resolve()
        output = "M 1 0 8:1 /p /workspace rw - ext4 d rw\nS 0 41ed 1 1\n"
        client = _client_with(_container_answering(output), system="Docker Desktop")
        orphan = MagicMock()
        orphan.id = "0ld"
        orphan.attrs = {
            "Config": {"WorkingDir": "/workspace"},
            "Mounts": [{"Type": "bind", "Source": str(repo.parent), "Destination": "/workspace"}],
        }
        client.containers.list.return_value = [orphan]
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            with pytest.raises(MountsRefusedError, match="another sandbox"):
                await DockerSandbox().start(str(repo))

    @pytest.mark.asyncio
    async def test_unreadable_records_refuse(self, tmp_path: Path) -> None:
        client = _client_with(_container_answering(""))
        live_workspaces.records_dir().parent.mkdir(parents=True, exist_ok=True)
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            with (
                patch(
                    "agent_forge.sandbox.live_workspaces.live_paths",
                    side_effect=PermissionError("denied"),
                ),
                pytest.raises(MountsRefusedError, match="which other sandboxes"),
            ):
                await sandbox.start(str(tmp_path))
        client.containers.run.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_projects_own_image_refuses_a_second_sandbox_on_the_folder(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path.resolve()
        client = _client_with(_container_answering(_table_for(repo)))
        config = SandboxConfig(image="team/custom:1")
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            first = DockerSandbox()
            await first.start(str(repo), config)
            assert first.describe()["mounts"] == "unconfirmed"
            with pytest.raises(MountsRefusedError, match="not one Agent Forge ships"):
                await DockerSandbox().start(str(repo), config)
            await first.stop()

    @pytest.mark.asyncio
    async def test_cancelling_during_the_check_stops_the_container(self, tmp_path: Path) -> None:
        container = MagicMock()
        container.id = "c0ffee"
        entered = threading.Event()
        release = threading.Event()

        def slow_probe(*_: object, **__: object) -> MagicMock:
            entered.set()
            release.wait(timeout=10)
            return MagicMock(output=(b"", b""))

        client = _client_with(container)
        container.exec_run.side_effect = slow_probe
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            task = asyncio.create_task(sandbox.start(str(tmp_path)))
            await asyncio.to_thread(entered.wait, 10)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            release.set()
        container.stop.assert_called_once()
        assert live_workspaces.live_paths(None) == []

    @pytest.mark.asyncio
    async def test_a_devcontainer_naming_a_shipped_image_gets_the_strict_rule(
        self, tmp_path: Path
    ) -> None:
        # Its settings can still load project code before the probe.
        repo = tmp_path.resolve()
        client = _client_with(_container_answering(_table_for(repo)))
        config = SandboxConfig(toolchain="devcontainer")
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            first = DockerSandbox()
            await first.start(str(repo), config)
            assert first.describe()["mounts"] == "unconfirmed"
            with pytest.raises(MountsRefusedError, match="not one Agent Forge ships"):
                await DockerSandbox().start(str(repo), config)
            await first.stop()

    @pytest.mark.asyncio
    async def test_a_container_that_goes_away_during_the_listing_is_not_an_error(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path.resolve()
        client = _client_with(_container_answering(_table_for(repo)))
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(str(repo))
            assert client.containers.list.call_args.kwargs["ignore_removed"] is True
            await sandbox.stop()

    @pytest.mark.asyncio
    async def test_a_worker_in_a_worktree_starts_beside_the_main_projects_sandbox(
        self, tmp_path: Path
    ) -> None:
        base = tmp_path.resolve()
        main, thread = base / "main", base / "thread"
        (main / ".git" / "worktrees" / "thread").mkdir(parents=True)
        thread.mkdir()
        (thread / ".git").write_text(f"gitdir: {main}/.git/worktrees/thread\n")
        (main / ".git" / "worktrees" / "thread" / "commondir").write_text("../..\n")
        config = SandboxConfig(image="team/custom:1")
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            binds = DockerSandbox()._binds(config, str(thread), None)
            assert str(main / ".git") in [bind.source for bind in binds]
            extra = "".join(
                f"M {9 + i} 1 8:1 {bind.walk} {bind.target} ro - ext4 d ro\n"
                for i, bind in enumerate(binds[1:])
            )
            client = _client_with(_container_answering(_table_for(thread, extra)))
            mock_docker.from_env.return_value = client
            chat = live_workspaces.register(str(main))
            worker = DockerSandbox()
            await worker.start(str(thread), config)
            await worker.stop()
            live_workspaces.unregister(chat)
            # A sandbox further up could rename the main project itself.
            live_workspaces.register(str(base))
            with pytest.raises(MountsRefusedError, match="another sandbox"):
                await DockerSandbox().start(str(thread), config)

    @pytest.mark.asyncio
    async def test_a_daemon_reached_over_ssh_is_not_local(self, tmp_path: Path) -> None:
        output = "M 1 0 8:1 /p /workspace rw - ext4 d rw\nS 0 41ed 1 1\n"
        client = _client_with(_container_answering(output))
        client.api.base_url = "http+docker://ssh"
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(str(tmp_path))
            assert sandbox.describe()["mounts"] == "unconfirmed"
            await sandbox.stop()

    @pytest.mark.asyncio
    async def test_a_container_carries_its_workspace_and_is_found_by_it(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path.resolve() / "app"
        repo.mkdir()
        output = "M 1 0 8:1 /p /workspace rw - ext4 d rw\nS 0 41ed 1 1\n"
        client = _client_with(_container_answering(output), system="Docker Desktop")
        other = MagicMock()
        other.id = "0ther"
        other.labels = {"agent-forge.workspace": str(repo.parent)}
        other.attrs = {}
        client.containers.list.return_value = [other]
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            with pytest.raises(MountsRefusedError, match="another sandbox"):
                await DockerSandbox().start(str(repo))
        labels = client.containers.run.call_args[1]["labels"]
        assert labels["agent-forge.workspace"] == str(repo)

    @pytest.mark.asyncio
    async def test_a_start_refused_before_the_container_leaves_no_live_record(
        self, tmp_path: Path
    ) -> None:
        """A folder the sandbox refuses outright must not block the next start there."""
        repo = tmp_path.resolve()
        client = _client_with(_container_answering(_table_for(repo)))
        with (
            patch("agent_forge.sandbox.docker.docker") as mock_docker,
            patch("agent_forge.host_git.disk_ignores_case", return_value=True),
        ):
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            with pytest.raises(SandboxStartupError, match="Move the project"):
                await sandbox.start(str(repo))
        client.containers.run.assert_not_called()
        client.containers.list.assert_not_called()
        assert live_workspaces.live_paths(None) == []
