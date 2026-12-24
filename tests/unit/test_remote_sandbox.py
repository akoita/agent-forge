"""RemoteSandbox against a local fake provider, and the E2B adapter with a fake SDK (#294)."""

from __future__ import annotations

import asyncio
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox import factory
from agent_forge.sandbox.base import ExecResult, SandboxConfig, SandboxState
from agent_forge.sandbox.providers import e2b
from agent_forge.sandbox.remote import (
    RemoteSandbox,
    egress_for,
    load_remote_provider,
)
from agent_forge.sandbox.remote_provider import (
    BLOCKED_CIDRS,
    ProviderCapabilities,
    RemoteEgress,
    RemoteMachine,
    RemoteMachineSpec,
    RemoteProcess,
    RemoteSandboxProvider,
)
from agent_forge.sandbox.remote_sync import WorkspaceSyncError

if TYPE_CHECKING:
    from collections.abc import Callable


# -- a provider whose "machine" is a folder on this host --------------------


class _LocalProcess(RemoteProcess):
    def __init__(self, proc: asyncio.subprocess.Process, on_output: Callable[[bytes], None]):
        self._proc = proc
        self._reader = asyncio.create_task(self._pump(on_output))

    async def _pump(self, on_output: Callable[[bytes], None]) -> None:
        assert self._proc.stdout is not None
        while chunk := await self._proc.stdout.read(1024):
            on_output(chunk)
        await self._proc.wait()

    @property
    def exit_code(self) -> int | None:
        return self._proc.returncode if self._reader.done() else None

    async def write(self, data: bytes) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.write(data)
        await self._proc.stdin.drain()

    async def kill(self) -> None:
        if self._proc.returncode is None:
            self._proc.kill()
        await self._reader


@dataclass
class _LocalMachine(RemoteMachine):
    spec: RemoteMachineSpec
    egress_history: list[RemoteEgress] = field(default_factory=list)
    destroyed: bool = False
    commands: list[str] = field(default_factory=list)

    @property
    def machine_id(self) -> str:
        return "local-1"

    async def run(
        self,
        command: str,
        *,
        timeout_seconds: float,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        as_root: bool = False,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecResult:
        del as_root
        self.commands.append(command)
        proc = subprocess.run(  # noqa: S603
            ["bash", "-c", command],  # noqa: S607
            capture_output=True,
            text=True,
            cwd=cwd,
            env={"PATH": "/usr/bin:/bin", **self.spec.env, **(env or {})},
            timeout=timeout_seconds,
            check=False,
        )
        if on_output is not None and proc.stdout:
            on_output(proc.stdout)
        return ExecResult(proc.returncode, proc.stdout, proc.stderr)

    async def read_bytes(self, path: str) -> bytes:
        return Path(path).read_bytes()

    async def write_bytes(self, path: str, data: bytes) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(data)

    async def spawn(
        self,
        command: str,
        *,
        pty: bool,
        env: dict[str, str] | None,
        cwd: str | None,
        on_output: Callable[[bytes], None],
    ) -> RemoteProcess:
        del pty, env
        proc = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=cwd,
        )
        return _LocalProcess(proc, on_output)

    async def set_egress(self, egress: RemoteEgress) -> None:
        self.egress_history.append(egress)

    async def is_alive(self) -> bool:
        return not self.destroyed

    async def destroy(self) -> None:
        self.destroyed = True


class _LocalProvider(RemoteSandboxProvider):
    name = "local"
    label = "Local test machine"
    capabilities = ProviderCapabilities(
        domain_allowlist=True,
        public_egress=True,
        live_egress=True,
        background_processes=True,
        sizing=True,
    )
    option_names = frozenset({"region"})

    def __init__(self) -> None:
        self.machines: list[_LocalMachine] = []

    async def create(self, spec: RemoteMachineSpec) -> RemoteMachine:
        machine = _LocalMachine(spec)
        machine.egress_history.append(spec.egress)
        self.machines.append(machine)
        return machine


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (root / "app.py").write_text("v = 1\n", encoding="utf-8")
    (root / "requirements.txt").write_text("requests\n", encoding="utf-8")
    return root


def _config(tmp_path: Path, **overrides: Any) -> SandboxConfig:
    remote_ws = tmp_path / "remote-ws"
    return SandboxConfig(backend="remote", workspace_path=str(remote_ws), **overrides)


async def test_round_trip_uploads_runs_and_syncs_back(repo: Path, tmp_path: Path) -> None:
    provider = _LocalProvider()
    sandbox = RemoteSandbox(provider)
    await sandbox.start(str(repo), _config(tmp_path))
    try:
        result = await sandbox.exec("cat app.py && echo 'v = 2' > app.py && touch new.txt")
        assert result.exit_code == 0
        assert result.stdout == "v = 1\n"
        # The host does not change until the sandbox stops.
        assert (repo / "app.py").read_text() == "v = 1\n"
        await sandbox.exec("echo '[core]\n\thooksPath = /tmp/evil' > .git/config")
        assert await sandbox.read_file(f"{tmp_path}/remote-ws/app.py") == "v = 2\n"
        await sandbox.write_file(f"{tmp_path}/remote-ws/written.txt", "hi")
        assert sandbox.describe()["backend"] == "remote"
        assert sandbox.describe()["label"] == "Local test machine"
    finally:
        await sandbox.stop()
    assert (repo / "app.py").read_text() == "v = 2\n"
    assert (repo / "new.txt").exists()
    assert (repo / "written.txt").read_text() == "hi"
    assert (repo / ".git" / "config").read_text() == "[core]\n"
    assert provider.machines[0].destroyed
    assert sandbox.last_sync is not None
    assert "app.py" in sandbox.last_sync.written


async def test_network_off_by_default_and_setup_uses_registries(repo: Path, tmp_path: Path) -> None:
    provider = _LocalProvider()
    sandbox = RemoteSandbox(provider)
    await sandbox.start(str(repo), _config(tmp_path, setup_command="echo setup > setup.txt"))
    try:
        history = provider.machines[0].egress_history
        # Setup ran with only the workspace's registries, then the network went off.
        assert history[0].domains == ("pypi.org", "files.pythonhosted.org")
        assert not history[0].allow_public
        assert history[-1].offline
        assert sandbox.network_mode == "off"

        policy = await sandbox.set_network_mode("open")
        assert policy is not None and policy.allow_any_public
        assert history[-1] == RemoteEgress(allow_public=True)
        await sandbox.set_network_mode("allowlist", extra_domains=["api.example.com"])
        assert "api.example.com" in history[-1].domains
        assert sandbox.network_status()["mode"] == "allowlist"
        await sandbox.set_network_mode("off")
        assert history[-1].offline
    finally:
        await sandbox.stop()
    assert (repo / "setup.txt").exists()


async def test_environment_is_sanitized(repo: Path, tmp_path: Path) -> None:
    provider = _LocalProvider()
    sandbox = RemoteSandbox(provider)
    cfg = _config(tmp_path, env_vars={"ANTHROPIC_API_KEY": "sk-x", "E2B_API_KEY": "e", "A": "1"})
    await sandbox.start(str(repo), cfg)
    await sandbox.stop()
    assert provider.machines[0].spec.env == {"A": "1"}


async def test_failed_setup_destroys_the_machine(repo: Path, tmp_path: Path) -> None:
    provider = _LocalProvider()
    sandbox = RemoteSandbox(provider)
    with pytest.raises(SandboxStartupError, match="setup_command failed"):
        await sandbox.start(str(repo), _config(tmp_path, setup_command="exit 3"))
    assert provider.machines[0].destroyed
    assert not await sandbox.is_alive()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"published_ports": ["8000:8000"]}, "publish ports"),
        ({"extra_ro_binds": ["/usr/share"]}, "mount host folders"),
        ({"remote_lifetime_seconds": 0}, "lifetime"),
    ],
)
async def test_unsupported_settings_fail_closed(
    repo: Path, tmp_path: Path, overrides: dict[str, Any], message: str
) -> None:
    provider = _LocalProvider()
    with pytest.raises(SandboxStartupError, match=message):
        await RemoteSandbox(provider).start(str(repo), _config(tmp_path, **overrides))
    assert provider.machines == []


async def test_hostile_workspace_is_refused_and_machine_still_deleted(
    repo: Path, tmp_path: Path
) -> None:
    provider = _LocalProvider()
    sandbox = RemoteSandbox(provider)
    await sandbox.start(str(repo), _config(tmp_path))
    await sandbox.exec("echo 'v = 9' > app.py && ln -s /etc/passwd leak")
    with pytest.raises(WorkspaceSyncError, match="links must be relative"):
        await sandbox.stop()
    assert provider.machines[0].destroyed
    assert (repo / "app.py").read_text() == "v = 1\n"
    assert not (repo / "leak").exists()


async def test_sessions_stream_output(repo: Path, tmp_path: Path) -> None:
    sandbox = RemoteSandbox(_LocalProvider())
    await sandbox.start(str(repo), _config(tmp_path))
    try:
        snap = await sandbox.start_session("echo started; read line; echo got $line", pty=False)
        snap = await sandbox.write_session(snap.session_id, "ping\n", wait_seconds=2)
        for _ in range(50):
            if not snap.running:
                break
            snap = await sandbox.poll_session(snap.session_id, wait_seconds=0.1)
        sessions = await sandbox.list_sessions()
        assert sessions[0].exit_code == 0
        assert "started" in sessions[0].page.text or "got ping" in snap.page.text
        long = await sandbox.start_session("sleep 30", pty=False)
        cancelled = await sandbox.cancel_session(long.session_id)
        assert not cancelled.running
    finally:
        await sandbox.stop()


class _KeepsRunningMachine(_LocalMachine):
    """Like a real provider: a dropped or timed-out command goes on running."""

    async def run(self, command: str, *, timeout_seconds: float, **options: Any) -> ExecResult:
        if not command.startswith("sleep"):
            return await super().run(command, timeout_seconds=timeout_seconds, **options)
        proc = await asyncio.create_subprocess_shell(
            command, env={"PATH": "/usr/bin:/bin", **options["env"]}
        )
        try:
            await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=timeout_seconds)
        except TimeoutError:
            return ExecResult(124, "", "Command timed out")
        return ExecResult(proc.returncode or 0, "", "")


async def _sleeping(seconds: int) -> bool:
    proc = await asyncio.create_subprocess_exec("pgrep", "-f", f"^sleep {seconds}$", stdout=-3)
    return await proc.wait() == 0


@pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="reads Linux /proc")
@pytest.mark.parametrize(("how", "seconds"), [("stop", 98771), ("time limit", 98772)])
async def test_a_command_cut_off_leaves_no_process(tmp_path: Path, how: str, seconds: int) -> None:
    sandbox = RemoteSandbox()
    sandbox._machine = _KeepsRunningMachine(RemoteMachineSpec())
    sandbox._state = SandboxState.RUNNING
    sandbox._config = _config(tmp_path)
    if how == "stop":
        running = asyncio.create_task(
            sandbox.exec(f"sleep {seconds} & sleep {seconds}", timeout_seconds=60)
        )
        while not await _sleeping(seconds):
            await asyncio.sleep(0.02)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    else:
        result = await sandbox.exec(f"sleep {seconds} & sleep {seconds}", timeout_seconds=1)
        assert result.exit_code == 124

    assert not await _sleeping(seconds)


def test_egress_mapping() -> None:
    assert egress_for(None).offline


def test_load_provider_errors() -> None:
    with pytest.raises(SandboxStartupError, match="needs a provider"):
        load_remote_provider("")
    with pytest.raises(SandboxStartupError, match="Unknown remote sandbox provider"):
        load_remote_provider("nope")
    assert load_remote_provider("e2b").name == "e2b"


def test_factory_never_picks_remote_automatically(monkeypatch: pytest.MonkeyPatch) -> None:
    assert factory.resolve_backend("remote") == "remote"
    assert isinstance(factory.create_sandbox(SandboxConfig(backend="remote")), RemoteSandbox)
    monkeypatch.setattr(
        factory, "check_native", lambda: SimpleNamespace(ok=False, detail="", hint="")
    )
    monkeypatch.setattr(factory, "_docker_available", lambda: False)
    with pytest.raises(SandboxStartupError, match="No sandbox can run"):
        factory.resolve_backend("auto")


# -- E2B adapter with a fake SDK ------------------------------------------------


class _CommandExitError(Exception):
    def __init__(self, exit_code: int, stdout: str, stderr: str) -> None:
        super().__init__(stderr)
        self.exit_code, self.stdout, self.stderr = exit_code, stdout, stderr


class _TimeoutError(Exception):
    pass


class _NotFoundError(Exception):
    pass


class _FakeE2BSandbox:
    def __init__(self, **options: Any) -> None:
        self.options = options
        self.sandbox_id = "sbx-1"
        self.runs: list[dict[str, Any]] = []
        self.network_updates: list[dict[str, Any]] = []
        self.killed = False
        self.commands = SimpleNamespace(run=self._run)
        self.files = SimpleNamespace(read=self._read, write=self._write)
        self.next_result: Any = SimpleNamespace(exit_code=0, stdout="ok", stderr="")

    async def _run(self, command: str, **kwargs: Any) -> Any:
        self.runs.append({"command": command, **kwargs})
        if isinstance(self.next_result, Exception):
            raise self.next_result
        return self.next_result

    async def _read(self, path: str, format: str) -> bytes:
        raise _NotFoundError(path)

    async def _write(self, path: str, data: bytes) -> None:
        del path, data

    async def update_network(self, network: dict[str, Any]) -> None:
        self.network_updates.append(network)

    async def is_running(self) -> bool:
        return not self.killed

    async def kill(self) -> None:
        self.killed = True


def _fake_sdk() -> SimpleNamespace:
    created: list[_FakeE2BSandbox] = []

    async def create(**options: Any) -> _FakeE2BSandbox:
        sandbox = _FakeE2BSandbox(**options)
        created.append(sandbox)
        return sandbox

    return SimpleNamespace(
        AsyncSandbox=SimpleNamespace(create=create),
        CommandExitException=_CommandExitError,
        TimeoutException=_TimeoutError,
        NotFoundException=_NotFoundError,
        PtySize=lambda rows, cols: (rows, cols),
        created=created,
    )


def test_e2b_network_options() -> None:
    assert e2b.network_options(RemoteEgress()) == {
        "deny_out": ["0.0.0.0/0"],
        "allow_public_traffic": False,
    }
    domains = e2b.network_options(RemoteEgress(domains=("pypi.org",)))
    assert domains["allow_out"] == ["pypi.org"]
    assert domains["deny_out"] == ["0.0.0.0/0"]
    assert domains["dns_servers"] == []  # no DNS channel out of the machine
    public = e2b.network_options(RemoteEgress(allow_public=True))
    assert public["deny_out"] == [c for c in BLOCKED_CIDRS if c != "0.0.0.0/8"]
    assert "169.254.0.0/16" in public["deny_out"]
    assert "allow_out" not in public


def test_e2b_hosts_script_replaces_managed_block() -> None:
    script = e2b.hosts_script({"pypi.org": ["151.101.0.223"]})
    assert "151.101.0.223 pypi.org" in script
    assert "/etc/hosts" in script


async def test_e2b_requires_key_and_keeps_it_out_of_the_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = _fake_sdk()
    provider = e2b.E2BProvider(sdk=sdk)
    monkeypatch.delenv("E2B_API_KEY", raising=False)
    assert "E2B_API_KEY" in provider.problem()
    with pytest.raises(SandboxStartupError, match="E2B_API_KEY"):
        await provider.create(RemoteMachineSpec())

    monkeypatch.setenv("E2B_API_KEY", "e2b_test_key")
    assert provider.problem() == ""
    machine = await provider.create(RemoteMachineSpec(env={"A": "1"}, lifetime_seconds=600))
    options = sdk.created[0].options
    assert options["api_key"] == "e2b_test_key"
    assert options["envs"] == {"A": "1"}
    assert options["allow_internet_access"] is False
    assert options["timeout"] == 600
    assert "e2b_test_key" not in str(options["envs"])
    await machine.destroy()
    assert sdk.created[0].killed


async def test_e2b_run_maps_exit_codes_and_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    sdk = _fake_sdk()
    monkeypatch.setenv("E2B_API_KEY", "k")
    machine = await e2b.E2BProvider(sdk=sdk).create(RemoteMachineSpec())
    raw = sdk.created[0]
    raw.next_result = _CommandExitError(2, "out", "err")
    assert await machine.run("false", timeout_seconds=5) == ExecResult(2, "out", "err")
    raw.next_result = _TimeoutError()
    assert (await machine.run("sleep 9", timeout_seconds=1)).exit_code == 124
    raw.next_result = SimpleNamespace(exit_code=0, stdout="", stderr="")
    await machine.run("id", timeout_seconds=5, as_root=True)
    assert raw.runs[-1]["user"] == "root"
    with pytest.raises(FileNotFoundError):
        await machine.read_bytes("/missing")


async def test_e2b_set_egress_updates_firewall_and_pins(monkeypatch: pytest.MonkeyPatch) -> None:
    sdk = _fake_sdk()
    monkeypatch.setenv("E2B_API_KEY", "k")

    async def fake_pins(domains: tuple[str, ...]) -> dict[str, list[str]]:
        return {d: ["203.0.113.7"] for d in domains if not d.startswith("*")}

    monkeypatch.setattr(e2b, "resolve_pins", fake_pins)
    machine = await e2b.E2BProvider(sdk=sdk).create(RemoteMachineSpec())
    raw = sdk.created[0]
    await machine.set_egress(RemoteEgress(domains=("pypi.org", "*.example.com")))
    update = raw.network_updates[-1]
    assert update["dns_servers"] == []
    assert "allow_public_traffic" not in update
    assert "203.0.113.7 pypi.org" in raw.runs[-1]["command"]
    assert "example.com" not in raw.runs[-1]["command"]
    await machine.set_egress(RemoteEgress())
    assert raw.network_updates[-1]["allow_internet_access"] is False


# -- capabilities and options (#539) ----------------------------------------


class _OfflineOnlyProvider(_LocalProvider):
    """A provider that declares nothing: offline machines only."""

    name = "bare"
    capabilities = ProviderCapabilities()
    option_names = frozenset()


@pytest.mark.parametrize(
    ("overrides", "missing"),
    [
        ({"network_mode": "open"}, "open network access"),
        ({"network_mode": "allowlist", "allowed_egress_domains": ["api.example.com"]}, "allowlist"),
        ({"network_mode": "registries"}, "allowlist"),
    ],
)
async def test_provider_without_capability_refuses_before_starting(
    repo: Path, tmp_path: Path, overrides: dict[str, Any], missing: str
) -> None:
    provider = _OfflineOnlyProvider()
    with pytest.raises(SandboxStartupError, match=missing):
        await RemoteSandbox(provider).start(str(repo), _config(tmp_path, **overrides))
    assert provider.machines == []


async def test_offline_only_provider_runs_offline_and_refuses_changes(
    repo: Path, tmp_path: Path
) -> None:
    provider = _OfflineOnlyProvider()
    sandbox = RemoteSandbox(provider)
    # setup_command gets no registries: the provider cannot narrow or reopen the network.
    await sandbox.start(str(repo), _config(tmp_path, setup_command="true"))
    try:
        assert all(e.offline for e in provider.machines[0].egress_history)
        assert not sandbox.supports_network_modes
        with pytest.raises(NotImplementedError, match="cannot change"):
            await sandbox.set_network_mode("open")
        with pytest.raises(NotImplementedError, match="terminal sessions"):
            await sandbox.start_session("sleep 1")
        assert sandbox.describe()["limits"].startswith("machine size")
    finally:
        await sandbox.stop()


async def test_live_change_refuses_a_rule_the_provider_cannot_enforce(
    repo: Path, tmp_path: Path
) -> None:
    class _NoPublic(_LocalProvider):
        capabilities = ProviderCapabilities(live_egress=True, domain_allowlist=True)

    provider = _NoPublic()
    sandbox = RemoteSandbox(provider)
    await sandbox.start(str(repo), _config(tmp_path))
    try:
        assert sandbox.supports_network_modes
        with pytest.raises(ValueError, match="open network access"):
            await sandbox.set_network_mode("open")
        assert provider.machines[0].egress_history[-1].offline
        await sandbox.set_network_mode("allowlist", extra_domains=["api.example.com"])
    finally:
        await sandbox.stop()


async def test_remote_options_reach_the_provider_and_unknown_keys_fail(
    repo: Path, tmp_path: Path
) -> None:
    provider = _LocalProvider()
    sandbox = RemoteSandbox(provider)
    await sandbox.start(str(repo), _config(tmp_path, remote_options={"region": "eu"}))
    await sandbox.stop()
    assert provider.machines[0].spec.options == {"region": "eu"}

    other = _LocalProvider()
    with pytest.raises(SandboxStartupError, match=r"remote_options token \(accepted: region\)"):
        await RemoteSandbox(other).start(
            str(repo), _config(tmp_path, remote_options={"token": "x"})
        )
    assert other.machines == []


def test_capabilities_default_to_offline_only() -> None:
    caps = ProviderCapabilities()
    assert caps.refuses(RemoteEgress()) == ""
    assert caps.refuses(RemoteEgress(allow_public=True))
    assert caps.refuses(RemoteEgress(domains=("pypi.org",)))
    assert RemoteSandboxProvider.capabilities == caps
    assert RemoteSandboxProvider.option_names == frozenset()


async def test_e2b_declares_capabilities_and_passes_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caps = e2b.E2BProvider.capabilities
    assert caps.domain_allowlist and caps.public_egress and caps.live_egress
    assert caps.background_processes and not caps.sizing
    assert e2b.E2BProvider.option_names == frozenset({"domain"})

    sdk = _fake_sdk()
    monkeypatch.setenv("E2B_API_KEY", "e2b_test_key")
    provider = e2b.E2BProvider(sdk=sdk)
    machine = await provider.create(RemoteMachineSpec(options={"domain": "e2b.internal.test"}))
    assert sdk.created[0].options["domain"] == "e2b.internal.test"
    await machine.destroy()
    plain = await provider.create(RemoteMachineSpec())
    assert "domain" not in sdk.created[1].options
    await plain.destroy()


def test_runner_passes_remote_options() -> None:
    from agent_forge.agent.runner import _remote_fields

    settings = SimpleNamespace(
        remote_provider="e2b",
        remote_template="",
        remote_lifetime_seconds=600,
        remote_options={"domain": "e2b.internal.test"},
    )
    assert _remote_fields(settings) == {
        "remote_provider": "e2b",
        "remote_lifetime_seconds": 600,
        "remote_options": {"domain": "e2b.internal.test"},
    }
    assert "remote_options" not in _remote_fields(SimpleNamespace())
