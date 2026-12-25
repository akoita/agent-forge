"""SeatbeltSandbox on a real Mac (#480). Runs in the macOS sandbox workflow."""

from __future__ import annotations

import asyncio
import platform
from pathlib import Path

import pytest

from agent_forge import held_files
from agent_forge.agent.approvals import ApprovalGate
from agent_forge.agent.core import react_loop
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.preflight import check_seatbelt
from agent_forge.sandbox.seatbelt import SeatbeltSandbox
from agent_forge.testing import ScriptedModel, call, reply
from agent_forge.tools import create_default_registry

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        platform.system() != "Darwin" or not check_seatbelt().ok, reason="needs macOS Seatbelt"
    ),
]


def _repo(tmp: Path) -> Path:
    home_tmp = Path.home() / ".af-sb-test"
    home_tmp.mkdir(exist_ok=True)
    repo = Path(home_tmp, tmp.name, "proj")
    (repo / ".git").mkdir(parents=True)
    (repo / "README.md").write_text("# hi\n", encoding="utf-8")
    return repo.resolve()


def _run(coro_factory: object) -> object:
    return asyncio.run(coro_factory())  # type: ignore[operator]


def test_workspace_is_the_real_path_and_writable(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    async def go() -> None:
        sb = SeatbeltSandbox()
        await sb.start(str(repo), SandboxConfig(backend="seatbelt"))
        try:
            assert sb.workspace_root == str(repo)
            pwd = await sb.exec("pwd")
            assert pwd.stdout.strip() == str(repo)
            await sb.write_file(f"{repo}/src/a.txt", "hello")
            assert await sb.read_file(f"{repo}/src/a.txt") == "hello"
            git = await sb.exec("git --version")
            assert git.exit_code == 0, git.stderr
        finally:
            await sb.stop()

    _run(go)


def test_a_folder_with_a_read_only_path_stays_in_place(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".agents" / "plugins").mkdir(parents=True)

    async def go() -> None:
        sb = SeatbeltSandbox()
        await sb.start(str(repo))
        try:
            assert (await sb.exec("mv .agents other")).exit_code != 0
            assert (await sb.exec("echo x > .agents/plugins/x")).exit_code != 0
            rest = await sb.exec("mkdir .agents/skills && echo a > .agents/skills/a")
            assert rest.exit_code == 0, rest.stderr
        finally:
            await sb.stop()

    _run(go)
    assert (repo / ".agents" / "skills" / "a").read_text(encoding="utf-8") == "a\n"
    assert not list((repo / ".agents" / "plugins").iterdir())
    assert not (repo / "other").exists()


def test_writes_outside_and_into_protected_paths_are_denied(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    outside = repo.parent / "outside.txt"

    async def go() -> None:
        sb = SeatbeltSandbox()
        await sb.start(str(repo))
        try:
            assert (await sb.exec(f"echo x > {outside}")).exit_code != 0
            hook = await sb.exec("mkdir -p .git/hooks && echo x > .git/hooks/pre-commit")
            assert hook.exit_code != 0
            cfg = await sb.exec("echo '[core]' >> .git/config")
            assert cfg.exit_code != 0
            secret = await sb.exec(f"ls {Path.home()}")
            assert secret.exit_code != 0
        finally:
            await sb.stop()

    _run(go)
    assert not outside.exists()
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()
    assert not (repo / ".git" / "config").exists()


def test_network_off_then_registries_through_the_proxy(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    curl = "curl -sS -o /dev/null -w '%{http_code}' --max-time 15"

    async def go() -> None:
        sb = SeatbeltSandbox()
        await sb.start(str(repo), SandboxConfig(backend="seatbelt", network_mode="off"))
        try:
            off = await sb.exec(f"{curl} https://pypi.org/simple/", timeout_seconds=30)
            assert off.stdout.strip() in ("", "000"), off.stdout
            await sb.set_network_mode("registries")
            ok = await sb.exec(f"{curl} https://pypi.org/simple/", timeout_seconds=30)
            assert ok.stdout.strip() == "200", (ok.stdout, ok.stderr)
            blocked = await sb.exec(f"{curl} https://example.com/", timeout_seconds=30)
            assert blocked.stdout.strip() != "200", blocked.stdout
            direct = await sb.exec(
                f"{curl} --noproxy '*' https://pypi.org/simple/", timeout_seconds=30
            )
            assert direct.stdout.strip() in ("", "000"), direct.stdout
        finally:
            await sb.stop()

    _run(go)


def test_background_session_runs_under_the_sandbox(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    async def go() -> None:
        sb = SeatbeltSandbox()
        await sb.start(str(repo))
        try:
            snap = await sb.start_session("echo session-ok; sleep 1", pty=False, wait_seconds=2)
            if "session-ok" not in snap.page.text:
                snap = await sb.poll_session(snap.session_id, wait_seconds=2)
            assert "session-ok" in snap.page.text
        finally:
            await sb.stop()

    _run(go)


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_published_ports_reach_a_loopback_server(tmp_path: Path) -> None:
    """#500: a host port relays to the sandbox's server; other ports cannot listen."""
    import urllib.request

    repo = _repo(tmp_path)
    (repo / "index.html").write_text("published-ok\n", encoding="utf-8")
    server_port, host_port = _free_port(), _free_port()

    async def go() -> None:
        sb = SeatbeltSandbox()
        await sb.start(
            str(repo),
            SandboxConfig(
                backend="seatbelt",
                network_enabled=True,
                published_ports=[f"{host_port}:{server_port}", str(server_port)],
            ),
        )
        try:
            unpublished = _free_port()
            for host in ("0.0.0.0", "127.0.0.1"):  # noqa: S104 - must be denied
                other = await sb.exec(
                    "python3 -c 'import socket; s = socket.socket(); "
                    f's.bind(("{host}", {unpublished})); print("BOUND")\''
                )
                assert "BOUND" not in other.stdout, f"{host}:{unpublished} is not published"
            await sb.start_session(
                f"python3 -m http.server {server_port} --bind 127.0.0.1",
                pty=False,
                wait_seconds=1,
            )
            body = ""
            for _ in range(50):
                try:
                    body = await asyncio.to_thread(
                        lambda: (
                            urllib.request.urlopen(
                                f"http://127.0.0.1:{host_port}/index.html", timeout=2
                            )
                            .read()
                            .decode()
                        )
                    )
                    break
                except OSError:
                    await asyncio.sleep(0.2)
            assert body == "published-ok\n"
            direct = await asyncio.to_thread(
                lambda: (
                    urllib.request.urlopen(f"http://127.0.0.1:{server_port}/index.html", timeout=2)
                    .read()
                    .decode()
                )
            )
            assert direct == "published-ok\n"
        finally:
            await sb.stop()

    _run(go)


_TOUCH_1GIB = (
    'python3 -c \'chunks = [bytearray(b"\\x01") * (32 * 1024 * 1024) for _ in range(32)]; '
    'print("ALLOCATED")\''
)


def test_memory_watchdog_kills_a_command_over_the_limit(tmp_path: Path) -> None:
    """#499: macOS ignores RLIMIT_AS, so the watchdog enforces memory_limit."""
    repo = _repo(tmp_path)

    async def go() -> None:
        sb = SeatbeltSandbox()
        await sb.start(str(repo), SandboxConfig(backend="seatbelt", memory_limit="256m"))
        try:
            small = await sb.exec("python3 -c 'print(len(bytearray(1024 * 1024)))'")
            assert small.exit_code == 0, small.stderr
            big = await sb.exec(_TOUCH_1GIB, timeout_seconds=60)
            assert big.exit_code == 137, (big.stdout, big.stderr)
            assert "ALLOCATED" not in big.stdout
            assert "256 MiB limit" in big.stderr
            assert "memory capped" in sb.describe()["limits"]
        finally:
            await sb.stop()

    _run(go)


def test_memory_watchdog_kills_a_background_session(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    async def go() -> None:
        sb = SeatbeltSandbox()
        await sb.start(str(repo), SandboxConfig(backend="seatbelt", memory_limit="256m"))
        try:
            snap = await sb.start_session(f"{_TOUCH_1GIB}; sleep 30", pty=False, wait_seconds=0.1)
            seen = snap.page.text
            for _ in range(100):
                snap = await sb.poll_session(snap.session_id, wait_seconds=0.1)
                seen += snap.page.text
                if not snap.running and "MiB limit" in seen:
                    break
            assert not snap.running
            assert "ALLOCATED" not in seen
            assert "256 MiB limit" in seen
        finally:
            await sb.stop()

    _run(go)


def test_local_servers_listen_only_after_the_user_allows_them(tmp_path: Path) -> None:
    """#500: listening is off by default, since Seatbelt cannot keep it on loopback."""
    repo = _repo(tmp_path)
    port = _free_port()
    bind = (
        "python3 -c 'import socket; s = socket.socket(); "
        f's.bind(("127.0.0.1", {port})); s.listen(); print("BOUND")\''
    )

    async def go() -> None:
        sb = SeatbeltSandbox()
        await sb.start(str(repo), SandboxConfig(backend="seatbelt"))
        try:
            before = await sb.exec(bind)
            assert "BOUND" not in before.stdout
            sb.allow_local_servers()
            after = await sb.exec(bind)
            assert "BOUND" in after.stdout, after.stderr
        finally:
            await sb.stop()

    _run(go)


def test_new_editor_settings_are_held(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".idea").mkdir()
    (repo / ".idea/mine.xml").write_text("mine", encoding="utf-8")
    script = "mkdir .vscode && echo '{}' > .vscode/tasks.json && echo ok > made.txt"
    script += "; chmod 555 ."  # must not keep the new files in
    (repo / "setup.sh").write_text(script, encoding="utf-8")

    async def go() -> AgentRun:
        sb = SeatbeltSandbox()
        await sb.start(str(repo), SandboxConfig(backend="seatbelt"))
        run = AgentRun(
            task="t",
            repo_path=str(repo),
            config=AgentConfig(model="scripted", context_enabled=False),
        )
        model = ScriptedModel([call("run_shell", command="sh setup.sh"), reply("done")])
        gate = ApprovalGate(mode="prompt", callback=None)
        try:
            await react_loop(run, model, create_default_registry(), sb, approval_gate=gate)
        finally:
            await sb.stop()
            repo.chmod(0o755)
        return run

    run = _run(go)
    assert isinstance(run, AgentRun)
    assert run.state is RunState.COMPLETED
    assert (repo / "made.txt").read_text(encoding="utf-8") == "ok\n"
    assert not (repo / ".vscode").exists()
    assert [held.paths for held in held_files.list_held(repo)] == [[".vscode/tasks.json"]]
    assert (repo / ".idea/mine.xml").read_text(encoding="utf-8") == "mine"
