"""Let the agent ask the user to open the sandbox network (RFC-008 phase 2)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent_forge.sandbox.egress_proxy import validate_egress_domain
from agent_forge.tools.base import Tool, ToolResult

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox

_MODES = ("registries", "allowlist", "open", "off")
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
    from agent_forge.agent.approvals import PROTECTED_WRITE_CATEGORY

    if category == PROTECTED_WRITE_CATEGORY:
        # Each write to hooks or editor settings needs its own answer.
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
            "decline unless the user tells you to."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": list(_MODES),
                    "description": "Network mode to switch to; 'off' closes the network.",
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
