"""E2B provider process lifecycle, liveness and setup paths with a fake SDK (#608).

``test_remote_sandbox.py`` covers create, run and egress. These tests cover what
keeps a paid remote VM from leaking work: background processes and PTYs,
their exit codes and kills, liveness, destroy, pin resolution and the SDK
loading error.
"""

from __future__ import annotations

import asyncio
import socket
from types import SimpleNamespace
from typing import Any

import pytest

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.providers import e2b
from agent_forge.sandbox.remote_provider import RemoteEgress, RemoteMachineSpec


class _CommandExit(Exception):  # noqa: N818 - mirrors the SDK's name
    def __init__(self, exit_code: Any) -> None:
        super().__init__(f"exit {exit_code}")
        self.exit_code = exit_code
        self.stdout = ""
        self.stderr = ""


class _Handle:
    """A background command or PTY whose end the test controls."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.done: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.kills = 0
        self.kill_ends_it = True

    async def wait(self) -> Any:
        outcome = await self.done
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def kill(self) -> bool:
        self.kills += 1
        if self.kill_ends_it and not self.done.done():
            self.done.set_exception(_CommandExit(137))
        return True


class _Commands:
    def __init__(self, sandbox: _Sandbox) -> None:
        self._sandbox = sandbox
        self.stdin: list[tuple[int, bytes]] = []
        self.run_calls: list[tuple[str, dict[str, Any]]] = []

    async def run(self, command: str, **kwargs: Any) -> Any:
        self.run_calls.append((command, kwargs))
        if kwargs.get("background"):
            handle = _Handle(pid=len(self.run_calls))
            self._sandbox.handles.append(handle)
            return handle
        return SimpleNamespace(exit_code=0, stdout="", stderr="")

    async def send_stdin(self, pid: int, data: bytes) -> None:
        self.stdin.append((pid, data))


class _Pty:
    def __init__(self, sandbox: _Sandbox) -> None:
        self._sandbox = sandbox
        self.created: list[dict[str, Any]] = []
        self.stdin: list[tuple[int, bytes]] = []

    async def create(self, size: Any, **kwargs: Any) -> _Handle:
        self.created.append({"size": size, **kwargs})
        handle = _Handle(pid=100 + len(self.created))
        self._sandbox.handles.append(handle)
        return handle

    async def send_stdin(self, pid: int, data: bytes) -> None:
        self.stdin.append((pid, data))


class _Sandbox:
    def __init__(self, **options: Any) -> None:
        self.options = options
        self.sandbox_id = "sbx-1"
        self.handles: list[_Handle] = []
        self.commands = _Commands(self)
        self.pty = _Pty(self)
        self.running: Any = True
        self.kills = 0

    async def is_running(self) -> bool:
        if isinstance(self.running, BaseException):
            raise self.running
        return bool(self.running)

    async def kill(self) -> None:
        self.kills += 1
        raise RuntimeError("already gone")  # destroy must swallow this


def _sdk(create_error: Exception | None = None) -> Any:
    created: list[_Sandbox] = []

    async def create(**options: Any) -> _Sandbox:
        if create_error is not None:
            raise create_error
        sandbox = _Sandbox(**options)
        created.append(sandbox)
        return sandbox

    return SimpleNamespace(
        AsyncSandbox=SimpleNamespace(create=create),
        CommandExitException=_CommandExit,
        TimeoutException=TimeoutError,
        NotFoundException=FileNotFoundError,
        PtySize=lambda rows, cols: (rows, cols),
        created=created,
    )


@pytest.fixture
def api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(e2b.API_KEY_ENV, "fake-e2b-key-for-tests")


async def _machine() -> tuple[e2b.E2BMachine, _Sandbox]:
    sdk = _sdk()
    machine = await e2b.E2BProvider(sdk=sdk).create(RemoteMachineSpec())
    assert isinstance(machine, e2b.E2BMachine)
    return machine, sdk.created[0]


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


# --- spawn --------------------------------------------------------------------


async def test_background_spawn_streams_bytes_and_reports_exit(api_key: None) -> None:
    machine, sandbox = await _machine()
    chunks: list[bytes] = []

    process = await machine.spawn(
        "make test", pty=False, env={"A": "1"}, cwd="/workspace", on_output=chunks.append
    )
    command, kwargs = sandbox.commands.run_calls[-1]
    assert command == "make test"
    assert kwargs["background"] is True
    assert kwargs["stdin"] is True
    assert kwargs["timeout"] == 0
    assert kwargs["envs"] == {"A": "1"}
    assert kwargs["cwd"] == "/workspace"

    kwargs["on_stdout"]("héllo")
    kwargs["on_stderr"]("!")
    assert chunks == ["héllo".encode(), b"!"]

    await process.write(b"y\n")
    handle = sandbox.handles[-1]
    assert sandbox.commands.stdin == [(handle.pid, b"y\n")]

    assert process.exit_code is None
    handle.done.set_result(SimpleNamespace(exit_code=3))
    await _settle()
    assert process.exit_code == 3


async def test_pty_spawn_execs_the_command_in_the_shell(api_key: None) -> None:
    machine, sandbox = await _machine()

    process = await machine.spawn(
        "python -i", pty=True, env=None, cwd=None, on_output=lambda _b: None
    )
    created = sandbox.pty.created[0]
    assert created["size"] == (24, 120)
    assert created["timeout"] == 0
    handle = sandbox.handles[-1]
    assert sandbox.pty.stdin == [(handle.pid, b"exec bash -c 'python -i'\n")]

    await process.write(b"1+1\n")
    assert sandbox.pty.stdin[-1] == (handle.pid, b"1+1\n")
    assert sandbox.commands.stdin == []


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (SimpleNamespace(exit_code=None), 0),
        (_CommandExit(2), 2),
        (_CommandExit("not-an-int"), -1),
        (ConnectionError("stream lost"), -1),
    ],
)
async def test_exit_codes_from_results_and_errors(
    api_key: None, outcome: Any, expected: int
) -> None:
    machine, sandbox = await _machine()
    process = await machine.spawn("x", pty=False, env=None, cwd=None, on_output=lambda _b: None)
    handle = sandbox.handles[-1]
    if isinstance(outcome, BaseException):
        handle.done.set_exception(outcome)
    else:
        handle.done.set_result(outcome)
    await _settle()
    assert process.exit_code == expected


# --- kill ---------------------------------------------------------------------


async def test_kill_ends_a_running_process(api_key: None) -> None:
    machine, sandbox = await _machine()
    process = await machine.spawn("sleep 1000", pty=False, env=None, cwd=None, on_output=print)

    await process.kill()

    assert sandbox.handles[-1].kills == 1
    assert process.exit_code == 137


async def test_kill_of_an_exited_process_does_nothing(api_key: None) -> None:
    machine, sandbox = await _machine()
    process = await machine.spawn("true", pty=False, env=None, cwd=None, on_output=print)
    sandbox.handles[-1].done.set_result(SimpleNamespace(exit_code=0))
    await _settle()

    await process.kill()

    assert sandbox.handles[-1].kills == 0
    assert process.exit_code == 0


async def test_kill_that_never_ends_the_process_marks_it_killed(
    api_key: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine, sandbox = await _machine()
    process = await machine.spawn("hang", pty=False, env=None, cwd=None, on_output=print)
    handle = sandbox.handles[-1]
    handle.kill_ends_it = False

    real_wait_for = asyncio.wait_for

    async def quick_wait_for(awaitable: Any, timeout: float) -> Any:
        return await real_wait_for(awaitable, timeout=min(timeout, 0.05))

    monkeypatch.setattr(e2b.asyncio, "wait_for", quick_wait_for)

    await process.kill()

    assert handle.kills == 1
    assert process.exit_code == -9


async def test_kill_survives_an_sdk_error(api_key: None) -> None:
    machine, sandbox = await _machine()
    process = await machine.spawn("x", pty=False, env=None, cwd=None, on_output=print)
    handle = sandbox.handles[-1]

    async def broken_kill() -> bool:
        handle.done.set_result(SimpleNamespace(exit_code=1))
        raise RuntimeError("API hiccup")

    handle.kill = broken_kill  # type: ignore[method-assign]

    await process.kill()

    assert process.exit_code == 1


# --- liveness and destroy ------------------------------------------------------


async def test_is_alive_follows_the_sandbox_and_fails_closed(api_key: None) -> None:
    machine, sandbox = await _machine()
    assert machine.machine_id == "sbx-1"
    assert await machine.is_alive() is True

    sandbox.running = False
    assert await machine.is_alive() is False

    sandbox.running = ConnectionError("API down")
    assert await machine.is_alive() is False


async def test_destroy_cancels_waiters_once_and_then_reports_dead(api_key: None) -> None:
    machine, sandbox = await _machine()
    process = await machine.spawn("sleep 9", pty=False, env=None, cwd=None, on_output=print)
    sandbox.running = True

    await machine.destroy()
    await machine.destroy()
    await _settle()

    assert sandbox.kills == 1
    assert process._waiter.cancelled()  # type: ignore[attr-defined]
    assert await machine.is_alive() is False


# --- create and SDK loading ---------------------------------------------------


async def test_failed_create_is_a_startup_error(api_key: None) -> None:
    provider = e2b.E2BProvider(sdk=_sdk(create_error=RuntimeError("quota exceeded")))

    with pytest.raises(SandboxStartupError, match="could not start a sandbox: quota exceeded"):
        await provider.create(RemoteMachineSpec())


async def test_offline_spec_disables_internet_and_sets_the_template(api_key: None) -> None:
    sdk = _sdk()
    await e2b.E2BProvider(sdk=sdk).create(RemoteMachineSpec(template="tpl-1"))

    options = sdk.created[0].options
    assert options["template"] == "tpl-1"
    assert options["allow_internet_access"] is False
    assert "domain" not in options


async def test_failed_pin_destroys_the_new_machine(
    api_key: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    sdk = _sdk()

    async def failing_run(self: Any, command: str, **kwargs: Any) -> Any:
        return SimpleNamespace(exit_code=1, stdout="", stderr="read-only /etc/hosts")

    monkeypatch.setattr(_Commands, "run", failing_run)

    with pytest.raises(SandboxStartupError, match="read-only /etc/hosts"):
        await e2b.E2BProvider(sdk=sdk).create(RemoteMachineSpec())
    assert sdk.created[0].kills == 1


def test_missing_sdk_is_a_clear_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_module(name: str) -> Any:
        raise ImportError(name)

    monkeypatch.setattr(e2b.importlib, "import_module", no_module)
    monkeypatch.setenv(e2b.API_KEY_ENV, "set")
    provider = e2b.E2BProvider()

    assert "pip install 'agent-forge[e2b]'" in provider.problem()
    with pytest.raises(SandboxStartupError, match=r"agent-forge\[e2b\]"):
        asyncio.run(provider.create(RemoteMachineSpec()))


def test_problem_is_empty_when_sdk_and_key_are_present(monkeypatch: pytest.MonkeyPatch) -> None:
    sdk = object()
    monkeypatch.setattr(e2b.importlib, "import_module", lambda _name: sdk)
    monkeypatch.setenv(e2b.API_KEY_ENV, "set")

    provider = e2b.E2BProvider()

    assert provider.problem() == ""
    assert provider._load_sdk() is sdk


# --- resolve_pins -------------------------------------------------------------


async def test_resolve_pins_skips_wildcards_and_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int, int]] = []

    async def fake_getaddrinfo(host: str, port: int, *, family: int) -> list[Any]:
        calls.append((host, port, family))
        if host == "gone.example":
            raise socket.gaierror("no such host")
        if host == "empty.example":
            return []
        return [
            (family, 1, 6, "", ("10.0.0.2", port)),
            (family, 1, 6, "", ("10.0.0.1", port)),
            (family, 2, 17, "", ("10.0.0.1", port)),
        ]

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)

    pins = await e2b.resolve_pins(
        ("*.cdn.example", "pypi.example", "gone.example", "empty.example")
    )

    assert pins == {"pypi.example": ["10.0.0.1", "10.0.0.2"]}
    assert [c[0] for c in calls] == ["pypi.example", "gone.example", "empty.example"]
    assert all(c[1] == 443 and c[2] == socket.AF_INET for c in calls)


def test_update_options_never_reopens_public_traffic() -> None:
    offline = e2b._update_options(RemoteEgress())
    assert offline["allow_internet_access"] is False
    assert "allow_public_traffic" not in offline

    domains = e2b._update_options(RemoteEgress(domains=("pypi.org",)))
    assert "allow_internet_access" not in domains
    assert domains["dns_servers"] == []
