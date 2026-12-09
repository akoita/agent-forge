"""Provider-neutral interface for sandboxes that run on a remote machine (#294).

A remote sandbox provider starts an isolated machine (for example a microVM)
somewhere else and runs the agent's commands in it. Agent Forge does not
operate the fleet: the provider does. :class:`~agent_forge.sandbox.remote.RemoteSandbox`
turns any provider into a :class:`~agent_forge.sandbox.base.Sandbox`, and adds
what every backend must guarantee: no network unless a mode allows it,
sanitized environment, workspace upload and a safe sync back to the host.

Provider credentials stay on the host. A provider reads its own key from the
host environment and never passes it into the machine.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.sandbox.base import ExecResult

#: Address ranges a remote machine never reaches in ``open`` mode: private,
#: loopback, link-local (cloud metadata), carrier-grade NAT and multicast.
BLOCKED_CIDRS: tuple[str, ...] = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "100.64.0.0/10",
    "0.0.0.0/8",
    "224.0.0.0/4",
)


@dataclass(frozen=True)
class RemoteEgress:
    """What a remote machine may reach, enforced by the provider's network layer.

    Attributes:
        domains: Hostnames or ``*.suffix`` rules the machine may reach on ports
            80 and 443. Empty with ``allow_public`` unset means no network.
        allow_public: Allow any public address; :data:`BLOCKED_CIDRS` stay blocked.
    """

    domains: tuple[str, ...] = ()
    allow_public: bool = False

    @property
    def offline(self) -> bool:
        """True when the machine may reach nothing at all."""
        return not self.allow_public and not self.domains


@dataclass(frozen=True)
class ProviderCapabilities:
    """What a provider can enforce. Anything left ``False`` is refused, never skipped.

    A provider that declares nothing runs machines with no network and no
    background processes. :class:`~agent_forge.sandbox.remote.RemoteSandbox`
    checks these before it starts a machine or changes its network, so a
    provider is never asked for a rule it would silently ignore.

    Attributes:
        domain_allowlist: Can limit egress to named domains (``registries`` and
            ``allowlist`` modes), with DNS unable to carry data out.
        public_egress: Can allow public addresses while blocking
            :data:`BLOCKED_CIDRS` (``open`` mode).
        live_egress: Can change a running machine's network rules. Needed for
            ``set_network_mode`` and for a ``setup_command`` that needs more
            network than the session.
        background_processes: Implements :meth:`RemoteMachine.spawn`, for
            terminal sessions.
        sizing: Applies the spec's CPU and memory. When ``False`` the template
            sets the size.
    """

    domain_allowlist: bool = False
    public_egress: bool = False
    live_egress: bool = False
    background_processes: bool = False
    sizing: bool = False

    def refuses(self, egress: RemoteEgress) -> str:
        """Why *egress* cannot be enforced, else ``""``."""
        if egress.allow_public and not self.public_egress:
            return "open network access with private ranges blocked"
        if not egress.allow_public and egress.domains and not self.domain_allowlist:
            return "a domain allowlist"
        return ""


@dataclass(frozen=True)
class RemoteMachineSpec:
    """What to start: size, lifetime, environment, network and provider options."""

    template: str = ""
    cpu_count: int = 1
    memory_mb: int = 512
    lifetime_seconds: int = 3600
    env: dict[str, str] = field(default_factory=dict)
    egress: RemoteEgress = field(default_factory=RemoteEgress)
    labels: dict[str, str] = field(default_factory=dict)
    #: Provider-specific settings from ``sandbox.remote_options``, already
    #: checked against :attr:`RemoteSandboxProvider.option_names`.
    options: dict[str, str] = field(default_factory=dict)


class RemoteProcess(ABC):
    """A background process on a remote machine, for terminal sessions."""

    @property
    @abstractmethod
    def exit_code(self) -> int | None:
        """The exit code once the process ended, else ``None``."""

    @abstractmethod
    async def write(self, data: bytes) -> None:
        """Send *data* to the process's standard input (or terminal)."""

    @abstractmethod
    async def kill(self) -> None:
        """Stop the process; a process that already ended is left alone."""


class RemoteMachine(ABC):
    """One running remote machine."""

    @property
    @abstractmethod
    def machine_id(self) -> str:
        """The provider's id for the machine, for logs and cleanup."""

    @abstractmethod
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
        """Run *command* with a shell and wait for it.

        A command that exceeds *timeout_seconds* returns exit code 124. A
        failing command returns its exit code; it does not raise.
        """

    @abstractmethod
    async def read_bytes(self, path: str) -> bytes:
        """Read a file; raise :class:`FileNotFoundError` when it is missing."""

    @abstractmethod
    async def write_bytes(self, path: str, data: bytes) -> None:
        """Write a file, creating parent folders."""

    @abstractmethod
    async def spawn(
        self,
        command: str,
        *,
        pty: bool,
        env: dict[str, str] | None,
        cwd: str | None,
        on_output: Callable[[bytes], None],
    ) -> RemoteProcess:
        """Start a background process whose output goes to *on_output*."""

    @abstractmethod
    async def set_egress(self, egress: RemoteEgress) -> None:
        """Replace the machine's network rules while it runs."""

    @abstractmethod
    async def is_alive(self) -> bool:
        """Whether the machine still runs."""

    @abstractmethod
    async def destroy(self) -> None:
        """Stop and delete the machine. Safe to call twice."""


class RemoteSandboxProvider(ABC):
    """Starts remote machines. One instance per sandbox."""

    #: Short name used in config (``sandbox.remote_provider``) and receipts.
    name: str = ""
    #: What the machine is, for people: ``E2B microVM``.
    label: str = ""
    #: What the provider can enforce; the default allows only offline machines.
    capabilities: ProviderCapabilities = ProviderCapabilities()
    #: Keys accepted in ``sandbox.remote_options``. Never secrets: a provider
    #: reads its credentials from the host environment.
    option_names: frozenset[str] = frozenset()

    def problem(self) -> str:
        """Why the provider cannot start a machine here (missing SDK or key), else ``""``."""
        return ""

    @abstractmethod
    async def create(self, spec: RemoteMachineSpec) -> RemoteMachine:
        """Start a machine.

        Raises:
            SandboxStartupError: The provider could not start it.
        """
