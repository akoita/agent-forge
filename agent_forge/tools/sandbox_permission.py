"""Let the agent ask the user to open the sandbox network (RFC-008 phase 2).

Mode ``local_servers`` asks to let servers listen in the macOS sandbox (#500).
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

from agent_forge.sandbox.egress_proxy import is_domain_allowed, validate_egress_domain
from agent_forge.sandbox.network_policy import EXACT_HOSTS_MODE
from agent_forge.tools.base import Tool, ToolResult

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox

_MODES = ("registries", "allowlist", "open", "off", "local_servers")
_LOCAL_SERVERS = "local_servers"
LOCAL_SERVERS_CATEGORY = "sandbox_local_servers"
_CATEGORY_PREFIX = "sandbox_network_"
_MAX_HOSTS = 20


def network_category(mode: str) -> str:
    """Approval category for a request to switch to *mode*."""
    return f"{_CATEGORY_PREFIX}{mode}"


def is_session_grantable(category: str) -> bool:
    """Whether "allow for this session" may cover future requests in *category*.

    Only registry access can be granted for the session. Allowlist and open
    requests name different hosts each time, so each one needs its own answer.
    """
    from agent_forge.agent.approvals import (
        CONNECTION_CHANGE_CATEGORY,
        LANDING_CATEGORY,
        PROTECTED_WRITE_CATEGORY,
        UNREADABLE_COMMAND_CATEGORY,
        UNREADABLE_INPUT_CATEGORY,
    )

    if category in (
        PROTECTED_WRITE_CATEGORY,
        LANDING_CATEGORY,
        CONNECTION_CHANGE_CATEGORY,
        UNREADABLE_INPUT_CATEGORY,
        UNREADABLE_COMMAND_CATEGORY,
    ):
        # Each write to hooks or editor settings, each landing, and each change in a
        # connected service needs its own answer, and so does a command nobody can read.
        return False
    return category == network_category("registries") or not category.startswith(_CATEGORY_PREFIX)


class RequestSandboxPermissionTool(Tool):
    """Ask the user to change the sandbox network mode; runs only after approval."""

    #: Always ask a person, even when the session's approval mode is ``auto``.
    approval_mode = "prompt"

    @property
    def name(self) -> str:
        return "request_sandbox_permission"

    @property
    def description(self) -> str:
        return (
            "Ask the user to open the sandbox network when a command fails because the "
            "network is off, for example installing dependencies. Prefer mode 'registries' "
            "(package registries only) for installs; use 'allowlist' with hosts for a "
            "specific API, and 'open' only when nothing narrower works. The user approves "
            "or declines; after approval, retry the command. Do not ask again after a "
            "decline unless the user tells you to. Use mode 'local_servers' when starting a "
            "server fails with 'Operation not permitted' while binding a port: the macOS "
            "sandbox lets servers listen only after the user agrees."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": list(_MODES),
                    "description": (
                        "Network mode to switch to; 'off' closes the network; "
                        "'local_servers' lets servers listen (macOS)."
                    ),
                },
                "hosts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Extra hostnames for mode 'allowlist' (e.g. api.github.com).",
                },
                "reason": {
                    "type": "string",
                    "description": "One sentence the user sees: what you need and why.",
                },
            },
            "required": ["mode", "reason"],
        }

    @property
    def requires_approval(self) -> bool:
        return True

    @property
    def approval_category(self) -> str:
        return network_category("registries")

    def approval_category_for(self, arguments: dict[str, Any]) -> str:
        """Category of this request, so a session grant for one mode never covers another."""
        mode = str(arguments.get("mode", "")).strip().lower()
        if mode == _LOCAL_SERVERS:
            # Not a network category: no access level grants it without asking,
            # because a listening server can be reachable from the user's LAN.
            return LOCAL_SERVERS_CATEGORY
        return network_category(mode if mode in _MODES else "unknown")

    def approval_summary(self, arguments: dict[str, Any]) -> str:
        mode = str(arguments.get("mode", "")).strip().lower()
        reason = str(arguments.get("reason", "")).strip()
        hosts = _hosts(arguments)
        what = {
            "registries": "Allow package downloads (package registries only).",
            "allowlist": f"Allow these hosts plus package registries: {', '.join(hosts)}.",
            "open": "Allow any public host. Your LAN and cloud metadata stay blocked.",
            "off": "Turn the sandbox network off.",
            _LOCAL_SERVERS: (
                "Let servers in the sandbox listen on any port. On macOS a server that "
                "listens on all interfaces can be reached from your network."
            ),
        }.get(mode, f"Change the sandbox network to {mode!r}.")
        return f"{what} {reason}".strip()

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Switch the network mode; the approval gate has already asked the user."""
        mode = str(arguments.get("mode", "")).strip().lower()
        if mode not in _MODES:
            return ToolResult(
                output="", error=f"Unknown mode {mode!r}; use {', '.join(_MODES)}", exit_code=1
            )
        try:
            hosts = [validate_egress_domain(host) for host in _hosts(arguments)]
        except ValueError as exc:
            return ToolResult(output="", error=str(exc), exit_code=1)
        if mode == _LOCAL_SERVERS:
            return _allow_local_servers(sandbox)
        if mode == "allowlist" and not hosts:
            return ToolResult(output="", error="Mode 'allowlist' needs hosts", exit_code=1)
        if not getattr(sandbox, "supports_network_modes", False):
            return ToolResult(
                output="",
                error=(
                    "This sandbox cannot change its network while running (it needs the "
                    "Docker backend). Tell the user what you need instead."
                ),
                exit_code=1,
            )
        try:
            policy = await sandbox.set_network_mode(mode, extra_domains=hosts)
        except (ValueError, NotImplementedError) as exc:
            return ToolResult(output="", error=str(exc), exit_code=1)
        if policy is None:
            return ToolResult(output="The sandbox network is off.", exit_code=0)
        return ToolResult(
            output=(
                f"Network mode is now {policy.describe()}. New commands reach these hosts "
                "through the proxy; retry the command that failed."
            ),
            exit_code=0,
        )


def _hosts(arguments: dict[str, Any]) -> list[str]:
    raw = arguments.get("hosts") or []
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw[:_MAX_HOSTS] if str(item).strip()]


def _allow_local_servers(sandbox: Sandbox) -> ToolResult:
    """Let servers listen; only the macOS sandbox blocks them by default."""
    allow = getattr(sandbox, "allow_local_servers", None)
    if not callable(allow):
        return ToolResult(
            output="Servers can already listen in this sandbox; retry the command.",
            exit_code=0,
        )
    allow()
    return ToolResult(
        output="Servers may now listen on any port. Retry the command that failed.",
        exit_code=0,
    )


HOST_ACCESS_TOOL = "request_host_access"
HOST_ACCESS_CATEGORY = f"{_CATEGORY_PREFIX}host"
"""Approval category of a thread's request to reach named hosts (ADR-055)."""

_MAX_THREAD_HOSTS = 5


def validate_thread_host(raw: str) -> str:
    """Normalize one host a thread asks for: an exact public hostname.

    Raises:
        ValueError: The host is empty, a wildcard, an IP literal, localhost,
            or carries a scheme, port or path.
    """
    host = validate_egress_domain(raw)
    if host.startswith("*."):
        msg = f"Ask for exact hostnames, not wildcards: '{raw}'"
        raise ValueError(msg)
    return host


def requested_thread_hosts(arguments: dict[str, Any]) -> tuple[str, ...]:
    """The hosts a thread's request names, normalized, without blanks or repeats.

    What the user is shown and what the sandbox is given both come from here, so
    an answer never covers a host that was not on screen.

    Raises:
        ValueError: No host, too many, or one that is not an exact public hostname.
    """
    raw = arguments.get("hosts")
    named = [str(item).strip() for item in raw] if isinstance(raw, list) else []
    hosts = tuple(dict.fromkeys(validate_thread_host(host) for host in named if host))
    if not hosts:
        msg = "Name at least one host"
        raise ValueError(msg)
    if len(hosts) > _MAX_THREAD_HOSTS:
        msg = f"Ask for at most {_MAX_THREAD_HOSTS} hosts"
        raise ValueError(msg)
    return hosts


def refused_hosts_note(sandbox: Sandbox, seen: int) -> str:
    """Tell the agent which hosts a command was refused, or ``""``.

    A program often reports a refused host badly, above all when an allowed host
    redirected it there. The agent then works around a download that the user
    would have allowed, and the user is never asked.

    Args:
        sandbox: Where the command ran.
        seen: ``len(sandbox.refused_hosts())`` before the command.
    """
    status = sandbox.network_status()
    if status.get("mode") == "open":
        return ""  # Only private addresses are refused there, and nobody can allow those.
    allowed = status.get("hosts")
    rules = [str(rule) for rule in allowed] if isinstance(allowed, list) else []
    hosts: list[str] = []
    for raw in sandbox.refused_hosts()[seen:]:
        # Sandboxed code picks these names, so only plain public hostnames are repeated.
        with contextlib.suppress(ValueError):
            host = validate_thread_host(raw)
            if host not in hosts and not is_domain_allowed(host, rules):
                hosts.append(host)
    if not hosts:
        return ""
    return (
        f"[The sandbox network refused: {', '.join(hosts[:_MAX_THREAD_HOSTS])}. An allowed host "
        "may have redirected there. If the task or its check needs it, ask the user for access "
        "with your permission tool before working around it: the final check starts in a fresh "
        "sandbox without your workaround. If you have no such tool, report the host.]"
    )


class RequestHostAccessTool(Tool):
    """Let a Super-Agent thread ask the user to reach named hosts for this run (ADR-055).

    Narrower than :class:`RequestSandboxPermissionTool`: it can only add exact
    hostnames, never open the network, and every request needs its own answer.
    Hosts the user allowed earlier in the run stay allowed; the grant ends when
    the thread's sandbox stops. Create one instance per run: it remembers the
    hosts granted to that run's sandbox.
    """

    #: Always ask a person, whatever the thread's approval mode.
    approval_mode = "prompt"

    def __init__(self) -> None:
        self._granted: list[str] = []
        #: The sandbox's network before the first grant, which later grants keep.
        self._base_mode: str | None = None

    @property
    def granted_hosts(self) -> tuple[str, ...]:
        """Hosts the user allowed in this run, in the order granted."""
        return tuple(self._granted)

    @property
    def name(self) -> str:
        return HOST_ACCESS_TOOL

    @property
    def description(self) -> str:
        return (
            "Ask the user to let this thread's sandbox reach specific public hosts, when a "
            "command fails because the host is blocked or the network is off (for example "
            "an API or a file download). Name exact hostnames such as upload.wikimedia.org, "
            "at most 5, and say in one sentence why. The user approves or declines; a grant "
            "lasts until this thread's run ends. After approval, retry the command. After a "
            "decline, do not ask again for the same host: report what you could not check."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "hosts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Exact hostnames, without scheme, port or path.",
                },
                "reason": {
                    "type": "string",
                    "description": "One sentence the user sees: what you need and why.",
                },
            },
            "required": ["hosts", "reason"],
        }

    @property
    def requires_approval(self) -> bool:
        return True

    @property
    def approval_category(self) -> str:
        return HOST_ACCESS_CATEGORY

    def approval_problem(self, arguments: dict[str, Any]) -> str:
        """Why this request cannot be granted, so nobody is asked about it, or ``""``."""
        try:
            requested_thread_hosts(arguments)
        except ValueError as exc:
            return str(exc)
        return ""

    def approval_summary(self, arguments: dict[str, Any]) -> str:
        try:
            hosts = ", ".join(requested_thread_hosts(arguments))
        except ValueError as exc:
            return f"Invalid host request: {exc}"
        reason = str(arguments.get("reason", "")).strip()
        return f"Let this thread reach {hosts} until its run ends. {reason}".strip()

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        """Add the hosts to the sandbox's allowlist; the user has already approved."""
        try:
            hosts = requested_thread_hosts(arguments)
        except ValueError as exc:
            return ToolResult(output="", error=str(exc), exit_code=1)
        if not getattr(sandbox, "supports_network_modes", False):
            return ToolResult(
                output="",
                error="This sandbox cannot change its network while running.",
                exit_code=1,
            )
        if self._base_mode is None:
            self._base_mode = str(getattr(sandbox, "network_mode", "off") or "off")
        if self._base_mode == "open":
            return ToolResult(
                output="This sandbox already reaches any public host; retry the command.",
                exit_code=0,
            )
        # From no network, allow exactly these hosts; from registries, keep the registries.
        mode = EXACT_HOSTS_MODE if self._base_mode == "off" else "allowlist"
        wanted = list(dict.fromkeys([*self._granted, *hosts]))
        try:
            policy = await sandbox.set_network_mode(mode, extra_domains=wanted)
        except (ValueError, NotImplementedError, RuntimeError) as exc:
            return ToolResult(output="", error=str(exc), exit_code=1)
        self._granted = wanted
        reach = policy.describe() if policy is not None else "off"
        return ToolResult(
            output=(
                f"Allowed until this run ends: {', '.join(hosts)}. The sandbox now reaches "
                f"{reach}. New commands reach them only through the proxy in HTTPS_PROXY; "
                "retry the command that failed. The sandbox has no direct route and usually "
                "no DNS, so an unknown-host or connection error now means the program, or a "
                "child process it started, ignores HTTPS_PROXY: give it the proxy in its own "
                "settings, taking the host, port, user and password from HTTPS_PROXY."
            ),
            exit_code=0,
        )
