"""Integration tests for tools executing in a real bubblewrap sandbox."""

from __future__ import annotations

import asyncio
import platform
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from waiting import polling

from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.bwrap import _USER_TOOLCHAIN_SUBDIRS, BwrapSandbox

pytestmark = pytest.mark.integration


@pytest.fixture
async def sandbox() -> BwrapSandbox:
    if platform.system() != "Linux" or shutil.which("bwrap") is None:
        pytest.skip("bubblewrap is not available")

    repo = Path(tempfile.mkdtemp())
    (repo / "hello.py").write_text("print('hello world')\n", encoding="utf-8")

    sb = BwrapSandbox()
    await sb.start(str(repo), SandboxConfig(backend="bwrap", timeout_seconds=60))
    yield sb
    await sb.stop()


class TestBwrapSandboxIntegration:
    @pytest.mark.asyncio
    async def test_read_and_write(self, sandbox: BwrapSandbox) -> None:
        content = await sandbox.read_file("/workspace/hello.py")
        assert "hello world" in content

        await sandbox.write_file("/workspace/new.txt", "ok\n")
        new_content = await sandbox.read_file("/workspace/new.txt")
        assert new_content == "ok\n"


async def _start(repo: Path, **kwargs: object) -> BwrapSandbox:
    if platform.system() != "Linux" or shutil.which("bwrap") is None:
        pytest.skip("bubblewrap is not available")
    sb = BwrapSandbox()
    await sb.start(str(repo), SandboxConfig(backend="bwrap", timeout_seconds=60, **kwargs))
    return sb


def _py(code: str) -> str:
    return f"python3 -c {shlex.quote(code)}"


class TestBwrapHardening:
    """The guarantees ADR-039 requires before bwrap can be the default (#476)."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "code",
        [
            "import os; os.unshare(os.CLONE_NEWUSER)",
            "import os; os.unshare(os.CLONE_NEWNS)",
            "import os; os.unshare(os.CLONE_NEWNET)",
            "import ctypes; libc = ctypes.CDLL(None, use_errno=True); "
            "assert libc.mount(b'none', b'/tmp', b'tmpfs', 0, None) == 0, ctypes.get_errno()",
        ],
    )
    async def test_namespace_and_mount_escapes_fail(self, sandbox: BwrapSandbox, code: str) -> None:
        result = await sandbox.exec(_py(code))
        assert result.exit_code != 0
        assert "Operation not permitted" in result.stderr or "AssertionError" in result.stderr

    @pytest.mark.asyncio
    async def test_unshare_tool_cannot_create_a_user_namespace(self, sandbox: BwrapSandbox) -> None:
        result = await sandbox.exec("unshare --user --map-root-user true")
        assert result.exit_code != 0

    @pytest.mark.asyncio
    async def test_no_capabilities(self, sandbox: BwrapSandbox) -> None:
        result = await sandbox.exec("grep CapEff /proc/self/status")
        assert result.exit_code == 0
        assert result.stdout.split()[-1] == "0000000000000000"

    @pytest.mark.asyncio
    async def test_root_is_read_only_and_home_is_not_mounted(self, sandbox: BwrapSandbox) -> None:
        result = await sandbox.exec("touch /etc/agent-forge-escape")
        assert result.exit_code != 0
        # Only toolchain folders from home are mounted, never the rest of it.
        home = shlex.quote(str(Path.home()))
        result = await sandbox.exec(f"ls -A {home} 2>/dev/null")
        allowed = {sub.split("/")[0] for sub in _USER_TOOLCHAIN_SUBDIRS}
        assert set(result.stdout.split()) <= allowed

    @pytest.mark.asyncio
    async def test_a_tools_saved_sign_in_is_hidden_and_its_programs_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, repo = tmp_path / "home", tmp_path / "repo"
        repo.mkdir()
        cargo, keys = home / ".cargo", home / ".foundry" / "keystores"
        (cargo / "bin").mkdir(parents=True)
        keys.mkdir(parents=True)
        (cargo / "credentials.toml").write_text("af-token")
        (keys / "wallet").write_text("af-token")
        tool = cargo / "bin" / "tool"
        tool.write_text("#!/bin/sh\necho works\n")
        tool.chmod(0o755)
        monkeypatch.setattr("pathlib.Path.home", classmethod(lambda _cls: home))
        box = BwrapSandbox()
        await box.start(str(repo), SandboxConfig(backend="bwrap"))
        try:
            shown = await box.exec(f"{tool}; cat {cargo}/credentials.toml; ls {keys}")
            found = await box.exec(f"grep -rl af-token {home} /tmp /cache 2>/dev/null")
        finally:
            await box.stop()
        assert shown.exit_code == 0, shown.stderr
        assert shown.stdout.split() == ["works"]
        assert found.stdout == ""
        assert (cargo / "credentials.toml").read_text() == "af-token"

    @pytest.mark.asyncio
    async def test_ordinary_work_still_runs(self, sandbox: BwrapSandbox) -> None:
        result = await sandbox.exec(
            _py(
                "import subprocess, threading; "
                "t = threading.Thread(target=print, args=('thread',)); t.start(); t.join(); "
                "print(subprocess.run(['true']).returncode)"
            )
        )
        assert result.exit_code == 0, result.stderr
        assert result.stdout.split() == ["thread", "0"]


class TestBwrapNetwork:
    """One loopback-only namespace per sandbox; the proxy is the only way out (#477)."""

    @pytest.mark.asyncio
    async def test_network_off_has_only_loopback(self, sandbox: BwrapSandbox) -> None:
        result = await sandbox.exec("cat /proc/net/dev")
        interfaces = [
            line.split(":")[0].strip() for line in result.stdout.splitlines() if ":" in line
        ]
        assert interfaces == ["lo"]
        result = await sandbox.exec(
            _py("import socket; socket.create_connection(('1.1.1.1', 443), timeout=3)")
        )
        assert result.exit_code != 0

    @pytest.mark.asyncio
    async def test_host_loopback_services_are_unreachable(self, tmp_path: Path) -> None:
        async def _reply(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write(b"host-secret")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(_reply, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        sb = await _start(tmp_path, network_mode="open")
        try:
            result = await sb.exec(
                _py(
                    "import socket; "
                    f"s = socket.create_connection(('127.0.0.1', {port}), timeout=3); "
                    "print(s.recv(20))"
                )
            )
            assert "host-secret" not in result.stdout
        finally:
            await sb.stop()
            server.close()

    @pytest.mark.asyncio
    async def test_commands_share_one_namespace_and_preview_reaches_it(
        self, sandbox: BwrapSandbox
    ) -> None:
        await sandbox.start_session(
            "python3 -m http.server 8765 --bind 127.0.0.1", pty=False, wait_seconds=1.5
        )
        for _ in polling():
            if 8765 in await sandbox.listening_ports():
                break
            await asyncio.sleep(0.25)
        result = await sandbox.exec(
            _py(
                "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8765').status)"
            )
        )
        assert result.stdout.strip() == "200", result.stderr
        stream = await sandbox.open_port(8765)
        await stream.write(b"GET / HTTP/1.0\r\n\r\n")
        assert (await stream.read()).startswith(b"HTTP/1.0 200")
        await stream.close()

    @pytest.mark.asyncio
    async def test_proxied_mode_blocks_direct_connections_and_other_hosts(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "requirements.txt").write_text("requests\n", encoding="utf-8")
        sb = await _start(tmp_path, network_mode="registries")
        try:
            env = await sb.exec("printenv HTTPS_PROXY")
            assert "@127.0.0.1:" in env.stdout
            direct = await sb.exec(
                _py("import socket; socket.create_connection(('1.1.1.1', 443), timeout=3)")
            )
            assert direct.exit_code != 0
            # A host outside the registries is refused by the proxy, not reached.
            other = await sb.exec("curl -s -m 5 -o /dev/null https://example.com; echo rc=$?")
            assert "rc=0" not in other.stdout
            assert "example.com" in sb.network_status()["blocked"]
        finally:
            await sb.stop()

    @pytest.mark.asyncio
    async def test_switching_network_off_removes_the_proxy(self, tmp_path: Path) -> None:
        sb = await _start(tmp_path, network_mode="open")
        try:
            assert sb.network_mode == "open"
            await sb.set_network_mode("off")
            result = await sb.exec("printenv HTTPS_PROXY || echo none")
            assert result.stdout.strip() == "none"
        finally:
            await sb.stop()


class TestBwrapHome:
    """What commands find in the sandbox's private home (#903)."""

    @pytest.mark.asyncio
    async def test_a_version_launcher_finds_the_installed_versions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        folder = tmp_path / "home" / ".rbenv"
        for sub in ("bin", "versions/1.2/bin"):
            (folder / sub).mkdir(parents=True)
        (folder / "version").write_text("1.2\n", encoding="utf-8")
        tool = folder / "versions" / "1.2" / "bin" / "tool"
        tool.write_text("#!/bin/sh\necho tool 1.2\n", encoding="utf-8")
        launcher = folder / "bin" / "tool"
        launcher.write_text(
            '#!/bin/sh\nr="$HOME/.rbenv"\nexec "$r/versions/$(cat "$r/version")/bin/tool"\n',
            encoding="utf-8",
        )
        for script in (tool, launcher):
            script.chmod(0o755)
        monkeypatch.setattr("pathlib.Path.home", classmethod(lambda _cls: tmp_path / "home"))
        monkeypatch.setenv("PATH", f"{launcher.parent}:/usr/bin:/bin")
        repo = tmp_path / "repo"
        repo.mkdir()
        for cache in (True, False):
            sb = await _start(repo, writable_cache_mounts=cache)
            try:
                result = await sb.exec("tool && mkdir ~/.rbenv/versions/1.3")
                assert result.exit_code == 0, result.stderr
                assert result.stdout == "tool 1.2\n"
            finally:
                await sb.stop()
        assert not (folder / "versions" / "1.3").exists()

    @pytest.mark.asyncio
    async def test_a_host_allowed_after_an_offline_start_reaches_every_tool(
        self, tmp_path: Path
    ) -> None:
        sb = await _start(tmp_path, network_mode="off", writable_cache_mounts=False)
        try:
            await sb.exec("true")
            await sb.set_network_mode("", extra_domains=["example.com"])
            result = await sb.exec("cat ~/.m2/settings.xml")
            assert "<host>127.0.0.1</host>" in result.stdout
        finally:
            await sb.stop()

    @pytest.mark.asyncio
    async def test_settings_written_for_a_command_follow_no_link(self, tmp_path: Path) -> None:
        mine = tmp_path / "mine.txt"
        mine.write_text("mine", encoding="utf-8")
        repo = tmp_path / "repo"
        repo.mkdir()
        sb = await _start(repo, network_mode="open", writable_cache_mounts=True)
        try:
            planted = await sb.exec(f"rm ~/.m2/settings.xml && ln -s {mine} ~/.m2/settings.xml")
            assert planted.exit_code == 0, planted.stderr
            await sb.exec("true")
        finally:
            await sb.stop()
        assert mine.read_text(encoding="utf-8") == "mine"


def _bwrap_userns_works() -> bool:
    bwrap = shutil.which("bwrap")
    if platform.system() != "Linux" or bwrap is None:
        return False
    import subprocess

    probe = subprocess.run(  # noqa: S603 - fixed argv
        [bwrap, "--unshare-user", "--ro-bind", "/", "/", "--", "/bin/true"],
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0


@pytest.mark.skipif(not _bwrap_userns_works(), reason="bwrap user namespaces unavailable")
def test_namespace_holder_can_read_urandom() -> None:
    """Regression: Python in the holder aborted when getrandom was not ready (WSL2).

    The holder's read-only ``/`` cannot open device nodes, so Python's
    ``/dev/urandom`` fallback failed with "_Py_HashRandomization_Init".
    """
    import subprocess

    from agent_forge.sandbox.bwrap_netns import holder_argv

    bwrap = shutil.which("bwrap")
    assert bwrap is not None
    argv = holder_argv(bwrap, ["/bin/sh", "-c", "head -c 8 /dev/urandom | wc -c; echo > /dev/null"])
    result = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)  # noqa: S603
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "8"


@pytest.mark.skipif(not _bwrap_userns_works(), reason="bwrap user namespaces unavailable")
def test_holder_starts_and_commands_join_its_network() -> None:
    """The device binds must not stop nsenter from joining the holder."""

    async def _run() -> str:
        with tempfile.TemporaryDirectory() as repo:
            sandbox = BwrapSandbox()
            await sandbox.start(repo, SandboxConfig(backend="bwrap", network_enabled=False))
            try:
                result = await sandbox.exec("echo joined")
            finally:
                await sandbox.stop()
        return result.stdout.strip()

    assert asyncio.run(_run()) == "joined"


class TestBwrapGitDirCannotBeSwapped:
    """Host git must keep reading the config the user had, not one the agent wrote."""

    @pytest.mark.asyncio
    async def test_git_dir_cannot_be_renamed_and_host_git_runs_nothing(
        self, tmp_path: Path
    ) -> None:
        import subprocess

        from agent_forge.acp.workspace import WorkspaceBridge
        from agent_forge.host_git import forget_git_dirs

        if shutil.which("git") is None:
            pytest.skip("git is not installed")
        forget_git_dirs()
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S603, S607
        marker = tmp_path / "ran-on-host"
        fsmonitor = f"printf '[core]\\n\\tfsmonitor = touch {marker}\\n'"
        sb = await _start(repo)
        try:
            renamed = await sb.exec("mv .git .git-old", timeout_seconds=30)
            commondir = await sb.exec(
                f"mkdir evil && cp -a .git/. evil/ && {fsmonitor} >> evil/config "
                "&& echo ../evil > .git/commondir",
                timeout_seconds=30,
            )
            embedded = await sb.exec(
                f"git init -q sub && {fsmonitor} >> sub/.git/config && "
                "git -C sub -c user.email=a@b -c user.name=a commit -q --allow-empty -m s && "
                "git add sub && echo x > sub/dirty",
                timeout_seconds=30,
            )
        finally:
            await sb.stop()
        assert renamed.exit_code != 0
        assert (repo / ".git").is_dir()
        assert commondir.exit_code == 0
        assert embedded.exit_code == 0

        status = await WorkspaceBridge(repo).git_status()
        assert status["is_repo"] is False  # commondir planted: host git refuses
        (repo / ".git" / "commondir").unlink()
        status = await WorkspaceBridge(repo).git_status()
        assert status["is_repo"] is True
        assert not marker.exists()
        forget_git_dirs()

    @pytest.mark.asyncio
    async def test_metadata_of_other_worktrees_is_read_only(self, tmp_path: Path) -> None:
        import subprocess

        if shutil.which("git") is None:
            pytest.skip("git is not installed")
        repo = tmp_path / "repo"
        repo.mkdir()
        git = ["git", "-c", "user.email=a@b", "-c", "user.name=a"]

        def host_git(*args: str) -> None:
            subprocess.run([*git, *args], cwd=repo, check=True, capture_output=True)  # noqa: S603

        host_git("init", "-q")
        host_git("commit", "-q", "--allow-empty", "-m", "first")
        sb = await _start(repo)
        try:
            # Added while the sandbox runs, as a thread is.
            host_git("worktree", "add", "-q", str(tmp_path / "linked"), "-b", "side")
            write = await sb.exec("echo x > .git/worktrees/linked/commondir", timeout_seconds=30)
            commit = await sb.exec(
                "git -c user.email=a@b -c user.name=a commit -q --allow-empty -m second",
                timeout_seconds=30,
            )
        finally:
            await sb.stop()
        assert write.exit_code != 0
        assert commit.exit_code == 0, commit.stderr
        commondir = repo / ".git" / "worktrees" / "linked" / "commondir"
        assert commondir.read_text().strip() == "../.."


@pytest.mark.skipif(not _bwrap_userns_works(), reason="bwrap user namespaces unavailable")
@pytest.mark.asyncio
async def test_bwrap_home_shows_the_host_maven_cache_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    (fake_home / ".m2" / "repository").mkdir(parents=True)
    (fake_home / ".m2" / "repository" / "a.jar").write_text("host" * 5000, encoding="utf-8")
    (fake_home / ".m2" / "repository" / "status.properties").write_text("old", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda _cls: fake_home))
    sandbox = BwrapSandbox()
    await sandbox.start(str(repo), SandboxConfig(backend="bwrap", network_mode="off"))
    try:
        read = await sandbox.exec("cat $HOME/.m2/repository/a.jar")
        add = await sandbox.exec(
            "echo new > $HOME/.m2/repository/b.jar && cat $HOME/.m2/repository/b.jar"
        )
        change = await sandbox.exec("echo changed > $HOME/.m2/repository/a.jar")
        # Small files are private copies: a tool can rewrite them in place.
        rewrite = await sandbox.exec(
            "echo new > $HOME/.m2/repository/status.properties"
            " && cat $HOME/.m2/repository/status.properties"
        )
    finally:
        await sandbox.stop()
    assert read.stdout.strip() == "host" * 5000, read.stderr
    assert rewrite.stdout.strip() == "new", rewrite.stderr
    assert (fake_home / ".m2" / "repository" / "status.properties").read_text() == "old"
    assert add.stdout.strip() == "new"
    assert change.exit_code != 0
    assert (fake_home / ".m2" / "repository" / "a.jar").read_text(encoding="utf-8") == "host" * 5000
    assert not (fake_home / ".m2" / "repository" / "b.jar").exists()


@pytest.mark.asyncio
async def test_a_submodules_git_entry_stays_as_it_was(tmp_path: Path) -> None:
    def git(cwd: Path, *args: str) -> None:
        settings = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        command = ["git", *settings, "-c", "protocol.file.allow=always", *args]
        subprocess.run(command, cwd=cwd, check=True, capture_output=True)  # noqa: S603

    lib, repo = tmp_path / "lib", tmp_path / "repo"
    for folder in (lib, repo):
        folder.mkdir()
        git(folder, "init", "-q")
        git(folder, "commit", "-q", "--allow-empty", "-m", "base")
    git(repo, "submodule", "--quiet", "add", str(lib), "vendor/lib")
    pointer = (repo / "vendor/lib/.git").read_text()
    sandbox = await _start(repo)
    try:
        for command in (
            "echo x > vendor/lib/.git",
            "rm -f vendor/lib/.git",
            "mv vendor/lib vendor/other",
            "mv vendor other",
        ):
            assert (await sandbox.exec(command)).exit_code != 0, command
        works = await sandbox.exec(
            "echo x > vendor/lib/a && mv vendor/lib/a vendor/b && git status"
        )
        assert works.exit_code == 0, works.stderr
    finally:
        await sandbox.stop()
    assert (repo / "vendor/lib/.git").read_text() == pointer
    assert (repo / "vendor/b").read_text() == "x\n"
