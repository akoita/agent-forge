"""A Docker sandbox shows a user database whose user lives in the sandbox HOME (#980)."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from docker.errors import APIError
from structlog.testing import capture_logs

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox import live_workspaces
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.container_mounts import Verdict, refusal
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.sandbox.passwd_view import container_passwd, write_container_passwd


def _user_databases(client: MagicMock) -> list[dict[str, object]]:
    return [
        mount
        for call in client.containers.run.call_args_list
        for mount in call.kwargs["mounts"]
        if mount["Target"] == "/etc/passwd"
    ]


def _refusal(text: str) -> APIError:
    return APIError("400 Client Error", response=MagicMock(status_code=400), explanation=text)


def _missing_source(path: str) -> APIError:
    """What Docker 29 answers when it does not find the source of a bind."""
    return _refusal(
        f'invalid mount config for type "bind": bind source path does not exist: {path}'
    )


@pytest.fixture
def client() -> MagicMock:
    container = MagicMock()
    container.exec_run.return_value = (0, (b"", b""))
    client = MagicMock()
    client.containers.run.return_value = container
    network = MagicMock()
    network.attrs = {"IPAM": {"Config": [{"Gateway": "127.0.0.1"}]}}
    network.name = "agent-forge-egress-test"
    client.networks.create.return_value = network
    return client


@pytest.fixture
def temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The computer's temporary folder, so a file left behind is seen."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "repo"
    folder.mkdir()
    return folder


class TestText:
    def test_root_and_the_sandbox_user(self) -> None:
        assert container_passwd(1000, 1001, "/cache/home").splitlines() == [
            "root:x:0:0::/root:/bin/sh",
            "sandbox:x:1000:1001::/cache/home:/bin/sh",
        ]

    def test_a_sandbox_that_runs_as_root_gets_one_line(self) -> None:
        assert container_passwd(0, 0, "/cache/home") == "root:x:0:0::/cache/home:/bin/sh\n"

    @pytest.mark.parametrize(
        "home", ["", "home", "~", "/a:b", "/a\nroot:x:0:0::/:/bin/sh", "/a\rb", "/a\x00", "/a\x7f"]
    )
    def test_a_home_that_would_break_the_line_is_refused(self, home: str) -> None:
        with pytest.raises(SandboxStartupError, match="as HOME"):
            container_passwd(1000, 1000, home)


class TestFile:
    def test_it_is_read_only_in_a_folder_only_the_user_can_enter(self, temp: Path) -> None:
        path = Path(write_container_passwd(1000, 1000, "/cache/home", []))
        assert path.parent.parent == temp
        assert stat.S_IMODE(path.stat().st_mode) == 0o444
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700

    @pytest.mark.parametrize("inside", [False, True])
    def test_it_is_never_inside_a_folder_a_sandbox_can_write_to(
        self, temp: Path, inside: bool
    ) -> None:
        workspace = temp.parent if inside else temp
        path = write_container_passwd(1000, 1000, "/cache/home", [str(workspace)])
        assert not path.startswith(f"{workspace}{os.sep}")
        assert list(temp.iterdir()) == []

    def test_no_place_outside_the_projects_refuses(self, temp: Path) -> None:
        with pytest.raises(SandboxStartupError, match="could not write its user database"):
            write_container_passwd(1000, 1000, "/cache/home", ["/"])
        assert list(temp.iterdir()) == []


class TestDocker:
    async def test_it_is_shown_read_only_and_removed_on_stop(
        self, client: MagicMock, temp: Path, repo: Path
    ) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            sandbox._host_uid = 1234
            await sandbox.start(str(repo), SandboxConfig(writable_cache_mounts=True))
            (mount,) = _user_databases(client)
            source = Path(str(mount["Source"]))
            assert mount["ReadOnly"] is True
            home = client.containers.run.call_args.kwargs["environment"]["HOME"]
            assert f"sandbox:x:1234:{os.getgid()}::{home}:/bin/sh" in source.read_text()
            # Checked like every other mount before the container is used.
            assert "/etc/passwd" in [bind.target for bind in sandbox._requested_binds]
            await sandbox.stop()
        assert list(temp.iterdir()) == []

    async def test_the_home_of_the_project_is_used(self, client: MagicMock, repo: Path) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(str(repo), SandboxConfig(env_vars={"HOME": "/tmp/mine"}))
            (mount,) = _user_databases(client)
            assert ":/tmp/mine:" in Path(str(mount["Source"])).read_text()
            await sandbox.stop()

    async def test_the_setup_container_shows_the_same_file(
        self, client: MagicMock, temp: Path, repo: Path
    ) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(
                str(repo), SandboxConfig(setup_command="true", writable_cache_mounts=False)
            )
            setup, agent = _user_databases(client)
            assert setup == agent
            homes = [
                call.kwargs["environment"]["HOME"] for call in client.containers.run.call_args_list
            ]
            assert homes == ["/cache/home", "/cache/home"]
            assert ":/cache/home:" in Path(str(agent["Source"])).read_text()
            await sandbox.stop()
        assert list(temp.iterdir()) == []

    @pytest.mark.parametrize("config", [SandboxConfig(setup_command="false"), SandboxConfig()])
    async def test_a_failed_start_leaves_no_file(
        self, client: MagicMock, temp: Path, repo: Path, config: SandboxConfig
    ) -> None:
        client.containers.run.return_value.exec_run.return_value = (1, (b"", b"no"))
        if not config.setup_command:
            client.containers.run.side_effect = RuntimeError("no daemon")
        with (
            patch("agent_forge.sandbox.docker.docker") as mock_docker,
            patch("agent_forge.sandbox.docker._START_RETRY_DELAY_S", 0),
        ):
            mock_docker.from_env.return_value = client
            with pytest.raises(SandboxStartupError):
                await DockerSandbox().start(str(repo), config)
        assert list(temp.iterdir()) == []

    async def test_git_folders_docker_cannot_see_are_left_out(
        self, client: MagicMock, repo: Path, tmp_path: Path
    ) -> None:
        container = client.containers.run.return_value
        source = tmp_path / "made"
        source.mkdir()
        (repo / "api").mkdir()

        def _run(**kwargs: Any) -> MagicMock:
            for mount in kwargs["mounts"]:
                if mount["Target"] != "/workspace":
                    raise _missing_source(mount["Source"])
            return container

        client.containers.run.side_effect = _run
        config = SandboxConfig(git_folders={"api": str(source), "gone": str(source)})
        with patch("agent_forge.sandbox.docker.docker") as mock_docker, capture_logs() as logs:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            link = tmp_path / "link"
            link.symlink_to(source)
            asked_for = SandboxConfig(git_folders={"api": str(link)})
            assert sandbox._binds(asked_for, str(repo), None)[-1].walk == str(link)
            await sandbox.start(str(repo), config)
            assert [bind.target for bind in sandbox._requested_binds] == ["/workspace"]
            await sandbox.stop()
        asked = client.containers.run.call_args_list[0].kwargs["mounts"]
        assert [m["Target"] for m in asked] == ["/workspace", "/etc/passwd", "/workspace/api/.git"]
        assert "sandbox_git_folders_not_shown" in [entry["event"] for entry in logs]

    @pytest.mark.parametrize("setup", ["", "true"])
    async def test_a_docker_that_cannot_see_the_file_starts_without_it(
        self, client: MagicMock, temp: Path, repo: Path, setup: str
    ) -> None:
        container = client.containers.run.return_value

        def _run(**kwargs: Any) -> MagicMock:
            for mount in kwargs["mounts"]:
                if mount["Target"] == "/etc/passwd":
                    raise _missing_source(mount["Source"])
            return container

        client.containers.run.side_effect = _run
        with patch("agent_forge.sandbox.docker.docker") as mock_docker, capture_logs() as logs:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(str(repo), SandboxConfig(setup_command=setup))
            assert "/workspace" in [bind.target for bind in sandbox._requested_binds]
            assert "/etc/passwd" not in [bind.target for bind in sandbox._requested_binds]
            await sandbox.stop()
        # Asked for once, then left out of every container of this sandbox.
        assert len(_user_databases(client)) == 1
        names = [entry["event"] for entry in logs]
        assert names.count("sandbox_user_database_not_shown") == 1
        assert list(temp.iterdir()) == []

    @pytest.mark.parametrize("missing", ["/workspace", "text"])
    async def test_any_other_mount_problem_still_fails(
        self, client: MagicMock, repo: Path, missing: str
    ) -> None:
        def _run(**kwargs: Any) -> MagicMock:
            sources = {mount["Target"]: mount["Source"] for mount in kwargs["mounts"]}
            if missing in sources:
                raise _missing_source(sources[missing])
            raise _refusal(f"error while mounting {sources['/etc/passwd']}")

        client.containers.run.side_effect = _run
        with (
            patch("agent_forge.sandbox.docker.docker") as mock_docker,
            patch("agent_forge.sandbox.docker._START_RETRY_DELAY_S", 0),
        ):
            mock_docker.from_env.return_value = client
            with pytest.raises(SandboxStartupError):
                await DockerSandbox().start(str(repo), SandboxConfig())
        # No attempt left the file out.
        assert len(_user_databases(client)) == client.containers.run.call_count

    async def test_a_refused_home_starts_no_container(
        self, client: MagicMock, temp: Path, repo: Path
    ) -> None:
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            with pytest.raises(SandboxStartupError, match="as HOME"):
                await DockerSandbox().start(str(repo), SandboxConfig(env_vars={"HOME": "/a:b"}))
        client.containers.run.assert_not_called()
        assert list(temp.iterdir()) == []
        assert live_workspaces.live_paths(None) == []


def test_an_image_that_does_not_show_the_file_is_refused_with_the_reason() -> None:
    verdict = Verdict(wrong=("/etc/passwd",), unknown_inside=(), unknown_outside=())
    for stock_image in (True, False):
        problem = refusal(
            verdict, local_daemon=False, stock_image=stock_image, sharing=[], above=[]
        )
        assert problem is not None
        assert "Use an image in which /etc/passwd is a plain file" in problem
