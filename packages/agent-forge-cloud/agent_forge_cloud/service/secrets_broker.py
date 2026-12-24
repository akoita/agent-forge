"""Host-brokered short-lived credential leases for managed system executions.

Secrets are validated and resolved strictly in host control-plane memory and
never serialized into persisted run specs or worker container environments.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from agent_forge_cloud.systems.schema import MultiAgentSystemSpec

_DEFAULT_SENSITIVE_ENV_VARS: frozenset[str] = frozenset(
    {
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENROUTER_API_KEY",
        "DEEPSEEK_API_KEY",
        "MISTRAL_API_KEY",
        "MOONSHOT_API_KEY",
        "AGENT_FORGE_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
        "GH_TOKEN",
    }
)


class SecretPolicyError(PermissionError):
    """Raised when a system requests disallowed secret access."""


class SecretLeaseError(RuntimeError):
    """Raised when a required host secret is missing, expired, or invalid."""


@dataclass(frozen=True)
class SecretLease:
    """Short-lived host-only secret lease handle issued for a single execution."""

    lease_id: str
    tenant_id: str
    execution_id: str
    secret_name: str
    expires_at: datetime
    revoked: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize metadata safe to log or inspect without revealing secret material."""
        return {
            "lease_id": self.lease_id,
            "tenant_id": self.tenant_id,
            "execution_id": self.execution_id,
            "secret_name": self.secret_name,
            "expires_at": self.expires_at.astimezone(UTC).isoformat(),
            "revoked": self.revoked,
        }


class HostSecretBroker:
    """Issues, resolves on host, and revokes short-lived per-execution secret leases."""

    def __init__(self) -> None:
        self._leases: dict[str, tuple[SecretLease, str]] = {}

    @staticmethod
    def validate_system_secrets(
        spec: MultiAgentSystemSpec,
        *,
        allowed_env_vars: Sequence[str] = (),
    ) -> None:
        """Enforce host-only scoping and optional tenant env-var allowlists."""
        allowed = {item.strip() for item in allowed_env_vars if item.strip()}
        for agent in spec.agents:
            for ref in agent.secrets:
                if ref.scope != "host_only":
                    msg = (
                        f"Agent '{agent.id}' secret '{ref.name}' must use scope='host_only' "
                        "in the managed control plane."
                    )
                    raise SecretPolicyError(msg)
                if allowed and ref.env_var not in allowed:
                    msg = (
                        f"Agent '{agent.id}' secret env_var '{ref.env_var}' is not "
                        "in the tenant's allowed_secret_env_vars policy."
                    )
                    raise SecretPolicyError(msg)

    def issue_execution_leases(
        self,
        spec: MultiAgentSystemSpec,
        *,
        tenant_id: str,
        execution_id: str,
        allowed_env_vars: Sequence[str] = (),
        ttl_seconds: float = 300.0,
        now: datetime | None = None,
    ) -> list[SecretLease]:
        """Validate and bind host secret values to opaque short-lived lease IDs."""
        self.validate_system_secrets(spec, allowed_env_vars=allowed_env_vars)
        current = now.astimezone(UTC) if now is not None else datetime.now(UTC)
        expires_at = current + timedelta(seconds=max(1.0, ttl_seconds))
        issued: list[SecretLease] = []

        for agent in spec.agents:
            for ref in agent.secrets:
                raw_value = os.environ.get(ref.env_var)
                if raw_value is None or not raw_value:
                    if ref.required:
                        msg = (
                            f"Required host secret '{ref.name}' (env {ref.env_var}) "
                            "is not set in the control-plane host environment."
                        )
                        raise SecretLeaseError(msg)
                    continue
                lease = SecretLease(
                    lease_id=secrets.token_urlsafe(24),
                    tenant_id=tenant_id,
                    execution_id=execution_id,
                    secret_name=f"{agent.id}:{ref.name}",
                    expires_at=expires_at,
                )
                self._leases[lease.lease_id] = (lease, raw_value)
                issued.append(lease)
        return issued

    def resolve_on_host(
        self,
        lease_id: str,
        *,
        tenant_id: str,
        now: datetime | None = None,
    ) -> str:
        """Resolve an active lease on the host if tenant, expiry, and revocation checks pass."""
        entry = self._leases.get(lease_id)
        if entry is None:
            msg = f"Unknown or revoked secret lease: {lease_id}"
            raise SecretLeaseError(msg)
        lease, value = entry
        if lease.revoked:
            msg = f"Secret lease {lease_id} has been revoked."
            raise SecretLeaseError(msg)
        if lease.tenant_id != tenant_id:
            msg = f"Secret lease {lease_id} does not belong to tenant '{tenant_id}'."
            raise SecretPolicyError(msg)
        current = now.astimezone(UTC) if now is not None else datetime.now(UTC)
        if current >= lease.expires_at:
            msg = f"Secret lease {lease_id} has expired."
            raise SecretLeaseError(msg)
        return value

    def revoke_execution_leases(self, execution_id: str) -> int:
        """Revoke and wipe all in-memory secrets bound to *execution_id*."""
        target_ids = [
            lease_id
            for lease_id, (lease, _) in self._leases.items()
            if lease.execution_id == execution_id
        ]
        for lease_id in target_ids:
            self._leases.pop(lease_id, None)
        return len(target_ids)

    def active_lease_count(self) -> int:
        """Return the number of active leases held in host memory."""
        return len(self._leases)

    @staticmethod
    def build_sanitized_worker_env(
        spec: MultiAgentSystemSpec,
        base_env: Mapping[str, str],
    ) -> dict[str, str]:
        """Strip all declared and standard host credentials before launching worker sandboxes."""
        declared = {ref.env_var for agent in spec.agents for ref in agent.secrets}
        blocked = declared | _DEFAULT_SENSITIVE_ENV_VARS
        return {key: val for key, val in base_env.items() if key not in blocked}


__all__ = [
    "HostSecretBroker",
    "SecretLease",
    "SecretLeaseError",
    "SecretPolicyError",
]
