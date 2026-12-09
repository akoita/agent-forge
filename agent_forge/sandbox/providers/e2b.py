"""E2B remote sandbox provider: each sandbox is a Firecracker microVM (#294, ADR-047).

Install with ``pip install 'agent-forge[e2b]'`` and set ``E2B_API_KEY`` in the
host environment. The key authenticates this process to E2B's API and never
enters the machine.

Network rules map to E2B's egress firewall:

* no network: ``allow_internet_access=False`` (deny ``0.0.0.0/0``);
* a domain list: deny ``0.0.0.0/0`` and allow the domains, which E2B matches
  by TLS SNI or HTTP ``Host``. DNS servers are closed (``dns_servers=[]``), so
  DNS cannot carry data out; the host resolves each exact domain and pins it in
  the machine's ``/etc/hosts``. Wildcard rules have nothing to pin and fail
  closed;
* any public host: deny :data:`~agent_forge.sandbox.remote_provider.BLOCKED_CIDRS`.

Sandbox URLs always require E2B's traffic token (``allow_public_traffic=False``).

``sandbox.remote_options`` accepts ``domain``: the API domain of a self-hosted
or bring-your-own-cloud E2B deployment. Empty uses E2B's cloud.
The template sets the machine's size: E2B refuses a CPU or memory request that
a fixed-size template does not offer, and the microVM bounds every process.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import os
import shlex
import socket
from typing import TYPE_CHECKING, Any, Final

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.base import ExecResult
from agent_forge.sandbox.remote_provider import (
    BLOCKED_CIDRS,
    ProviderCapabilities,
    RemoteEgress,
    RemoteMachine,
    RemoteMachineSpec,
    RemoteProcess,
    RemoteSandboxProvider,
)

if TYPE_CHECKING:
    from collections.abc import Callable

#: Host environment variable that holds the E2B API key.
API_KEY_ENV: Final = "E2B_API_KEY"
_ALL_TRAFFIC: Final = "0.0.0.0/0"
#: Ranges E2B's API refuses in ``deny_out`` (``invalid denied CIDR``). ``0.0.0.0/8``
#: is "this network": inside the microVM it can only reach the VM itself.
_E2B_REJECTS: Final = frozenset({"0.0.0.0/8"})
_HOSTS_BEGIN: Final = "# agent-forge egress pins begin"
_HOSTS_END: Final = "# agent-forge egress pins end"
_PTY_ROWS: Final = 24
_PTY_COLS: Final = 120


def network_options(egress: RemoteEgress) -> dict[str, Any]:
    """E2B ``network`` options that enforce *egress*."""
    if egress.allow_public:
        denied = [cidr for cidr in BLOCKED_CIDRS if cidr not in _E2B_REJECTS]
        return {"deny_out": denied, "allow_public_traffic": False}
    if egress.offline:
        return {"deny_out": [_ALL_TRAFFIC], "allow_public_traffic": False}
    return {
        "allow_out": list(egress.domains),
        "deny_out": [_ALL_TRAFFIC],
        "dns_servers": [],
        "allow_public_traffic": False,
    }


def _update_options(egress: RemoteEgress) -> dict[str, Any]:
    # update_network replaces every field; allow_public_traffic is fixed at create.
    options = network_options(egress)
    options.pop("allow_public_traffic", None)
    if egress.offline:
        options["allow_internet_access"] = False
    return options


async def resolve_pins(domains: tuple[str, ...]) -> dict[str, list[str]]:
    """IPv4 addresses for each exact domain, resolved on the host; wildcards are skipped."""
    loop = asyncio.get_running_loop()
    pins: dict[str, list[str]] = {}
    for domain in domains:
        if domain.startswith("*"):
            continue
        try:
            infos = await loop.getaddrinfo(domain, 443, family=socket.AF_INET)
        except OSError:
            continue
        addresses = sorted({str(info[4][0]) for info in infos})
        if addresses:
            pins[domain] = addresses
    return pins


def hosts_script(pins: dict[str, list[str]]) -> str:
    """Shell that replaces the managed block of ``/etc/hosts`` with *pins*."""
    lines = [_HOSTS_BEGIN]
    lines.extend(f"{addr} {domain}" for domain, addrs in pins.items() for addr in addrs)
    lines.append(_HOSTS_END)
    block = shlex.quote("\n".join(lines) + "\n")
    begin, end = shlex.quote(_HOSTS_BEGIN), shlex.quote(_HOSTS_END)
    return (
        f"tmp=$(mktemp) && awk -v b={begin} -v e={end} "
        "'$0==b{skip=1;next} $0==e{skip=0;next} !skip' /etc/hosts > \"$tmp\" && "
        f'printf %s {block} >> "$tmp" && cat "$tmp" > /etc/hosts && rm -f "$tmp"'
    )


class _E2BProcess(RemoteProcess):
    def __init__(self, handle: Any, *, pty: bool, sandbox: Any) -> None:
        self._handle = handle
        self._pty = pty
        self._sandbox = sandbox
        self._exit_code: int | None = None
        self._waiter = asyncio.create_task(self._wait())

    async def _wait(self) -> None:
        try:
            result = await self._handle.wait()
            self._exit_code = int(getattr(result, "exit_code", 0) or 0)
        except Exception as exc:  # noqa: BLE001 - CommandExitException carries the code
            code = getattr(exc, "exit_code", None)
            self._exit_code = int(code) if isinstance(code, int) else -1

    @property
    def exit_code(self) -> int | None:
        return self._exit_code

    async def write(self, data: bytes) -> None:
        if self._pty:
            await self._sandbox.pty.send_stdin(self._handle.pid, data)
        else:
            await self._sandbox.commands.send_stdin(self._handle.pid, data)

    async def kill(self) -> None:
        if self._exit_code is not None:
            return
        with contextlib.suppress(Exception):
            await self._handle.kill()
        with contextlib.suppress(asyncio.TimeoutError, Exception):
            await asyncio.wait_for(asyncio.shield(self._waiter), timeout=2)
        if self._exit_code is None:
            self._exit_code = -9


class E2BMachine(RemoteMachine):
    """One E2B sandbox."""

    def __init__(self, sdk: Any, sandbox: Any) -> None:
        self._sdk = sdk
        self._sandbox = sandbox
        self._destroyed = False
        self._processes: list[_E2BProcess] = []

    @property
    def machine_id(self) -> str:
        return str(self._sandbox.sandbox_id)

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
        try:
            result = await self._sandbox.commands.run(
                command,
                envs=env,
                cwd=cwd,
                user="root" if as_root else None,
                on_stdout=on_output,
                on_stderr=on_output,
                timeout=timeout_seconds,
            )
        except self._sdk.CommandExitException as exc:
            return ExecResult(int(exc.exit_code), exc.stdout or "", exc.stderr or "")
        except self._sdk.TimeoutException:
            return ExecResult(124, "", f"Command timed out after {timeout_seconds:g}s")
        return ExecResult(int(result.exit_code), result.stdout or "", result.stderr or "")

    async def read_bytes(self, path: str) -> bytes:
        try:
            data = await self._sandbox.files.read(path, format="bytes")
        except self._sdk.NotFoundException as exc:
            msg = f"File not found in sandbox: {path}"
            raise FileNotFoundError(msg) from exc
        return bytes(data)

    async def write_bytes(self, path: str, data: bytes) -> None:
        await self._sandbox.files.write(path, data)

    async def spawn(
        self,
        command: str,
        *,
        pty: bool,
        env: dict[str, str] | None,
        cwd: str | None,
        on_output: Callable[[bytes], None],
    ) -> RemoteProcess:
        if pty:
            handle = await self._sandbox.pty.create(
                self._sdk.PtySize(rows=_PTY_ROWS, cols=_PTY_COLS),
                on_data=on_output,
                cwd=cwd,
                envs=env,
                timeout=0,
            )
            # The PTY runs a shell; exec replaces it so the session ends with the command.
            line = f"exec bash -c {shlex.quote(command)}\n".encode()
            await self._sandbox.pty.send_stdin(handle.pid, line)
        else:

            def _text(chunk: str) -> None:
                on_output(chunk.encode("utf-8"))

            handle = await self._sandbox.commands.run(
                command,
                background=True,
                envs=env,
                cwd=cwd,
                stdin=True,
                on_stdout=_text,
                on_stderr=_text,
                timeout=0,
            )
        process = _E2BProcess(handle, pty=pty, sandbox=self._sandbox)
        self._processes.append(process)
        return process

    async def set_egress(self, egress: RemoteEgress) -> None:
        await self._sandbox.update_network(_update_options(egress))
        await self._pin(egress)

    async def _pin(self, egress: RemoteEgress) -> None:
        pins = {} if egress.offline or egress.allow_public else await resolve_pins(egress.domains)
        result = await self.run(hosts_script(pins), timeout_seconds=30, as_root=True)
        if result.exit_code != 0:
            msg = f"Cannot pin allowed hosts on the E2B sandbox: {result.stderr.strip()}"
            raise SandboxStartupError(msg)

    async def is_alive(self) -> bool:
        if self._destroyed:
            return False
        try:
            return bool(await self._sandbox.is_running())
        except Exception:  # noqa: BLE001
            return False

    async def destroy(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        for process in self._processes:
            process._waiter.cancel()
        with contextlib.suppress(Exception):
            await self._sandbox.kill()


class E2BProvider(RemoteSandboxProvider):
    """Starts E2B sandboxes (Firecracker microVMs) with the host's ``E2B_API_KEY``."""

    name = "e2b"
    label = "E2B microVM"
    capabilities = ProviderCapabilities(
        domain_allowlist=True,
        public_egress=True,
        live_egress=True,
        background_processes=True,
        sizing=False,
    )
    option_names = frozenset({"domain"})

    def __init__(self, sdk: Any = None) -> None:
        self._sdk = sdk

    def _load_sdk(self) -> Any:
        if self._sdk is None:
            try:
                self._sdk = importlib.import_module("e2b")
            except ImportError as exc:
                msg = "The E2B provider needs its SDK: pip install 'agent-forge[e2b]'"
                raise SandboxStartupError(msg) from exc
        return self._sdk

    def problem(self) -> str:
        """Why no E2B sandbox can start here, else ``""``."""
        try:
            self._load_sdk()
        except SandboxStartupError as exc:
            return str(exc)
        if not os.environ.get(API_KEY_ENV, "").strip():
            return f"{API_KEY_ENV} is not set"
        return ""

    async def create(self, spec: RemoteMachineSpec) -> RemoteMachine:
        sdk = self._load_sdk()
        api_key = os.environ.get(API_KEY_ENV, "").strip()
        if not api_key:
            msg = f"The E2B provider needs an API key: set {API_KEY_ENV} on this machine."
            raise SandboxStartupError(msg)
        options: dict[str, Any] = {
            "timeout": spec.lifetime_seconds,
            "metadata": dict(spec.labels),
            "envs": dict(spec.env),
            "network": network_options(spec.egress),
            "api_key": api_key,
        }
        if spec.template:
            options["template"] = spec.template
        domain = spec.options.get("domain", "").strip()
        if domain:
            options["domain"] = domain
        if spec.egress.offline:
            options["allow_internet_access"] = False
        try:
            sandbox = await sdk.AsyncSandbox.create(**options)
        except Exception as exc:
            msg = f"E2B could not start a sandbox: {exc}"
            raise SandboxStartupError(msg) from exc
        machine = E2BMachine(sdk, sandbox)
        try:
            await machine._pin(spec.egress)
        except BaseException:
            await machine.destroy()
            raise
        return machine
