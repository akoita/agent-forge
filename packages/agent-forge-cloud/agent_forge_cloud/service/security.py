"""Internal authentication and policy models for hosted service mode."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

AllowedSourceKind = Literal[
    "archive_uri", "repository_uri", "git_repository", "local_path", "upload"
]
TenantRole = Literal["viewer", "operator", "deployer", "admin"]

TENANT_ROLE_RANK: dict[TenantRole, int] = {
    "viewer": 1,
    "operator": 2,
    "deployer": 3,
    "admin": 4,
}
_TENANT_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

if TYPE_CHECKING:
    from pathlib import Path


def _default_allowed_source_kinds() -> list[AllowedSourceKind]:
    return ["archive_uri", "repository_uri", "git_repository"]


def _default_tenant_roles() -> list[TenantRole]:
    return ["operator"]


def validate_tenant_slug(value: str) -> str:
    """Validate and return a safe tenant identifier slug."""
    cleaned = value.strip()
    if not _TENANT_SLUG_RE.match(cleaned):
        msg = f"Invalid tenant identifier {value!r}; expected ^[a-zA-Z0-9][a-zA-Z0-9._-]{{0,63}}$"
        raise ValueError(msg)
    return cleaned


class ServiceClientPolicy(BaseModel):
    """Configuration for a single hosted-service client."""

    model_config = ConfigDict(extra="forbid")

    api_key_env: str
    allowed_profiles: list[str] = Field(default_factory=list)
    allowed_report_schemas: list[str]
    allowed_source_kinds: list[AllowedSourceKind] = Field(
        default_factory=_default_allowed_source_kinds
    )
    max_active_runs: int = Field(default=1, ge=1)
    max_runs_per_day: int = Field(default=25, ge=1)
    allow_local_path: bool = False
    # Conversations with approvals (RFC 014).
    allow_conversations: bool = False
    max_conversations: int = Field(default=3, ge=1)
    # Multi-tenant control-plane RBAC and quota controls (#253).
    tenant_id: str | None = None
    roles: list[TenantRole] = Field(default_factory=_default_tenant_roles)
    allowed_egress_domains: list[str] = Field(default_factory=list)
    allowed_secret_env_vars: list[str] = Field(default_factory=list)
    max_systems: int = Field(default=20, ge=1)
    max_concurrent_system_runs: int = Field(default=3, ge=1)
    max_daily_tokens: int = Field(default=2_000_000, ge=1000)
    max_daily_spend_usd: float = Field(default=50.0, ge=0.0)


@dataclass(frozen=True)
class TenantContext:
    """Authenticated tenant identity and effective RBAC roles."""

    tenant_id: str
    principal_id: str
    roles: frozenset[TenantRole]
    policy: ServiceClientPolicy | None = None


def has_role(ctx: TenantContext, required: TenantRole) -> bool:
    """Return True if *ctx* holds at least *required* role privilege."""
    if not ctx.roles:
        return False
    highest = max(TENANT_ROLE_RANK[role] for role in ctx.roles)
    return highest >= TENANT_ROLE_RANK[required]


def tenant_context_from_policy(
    client_service_id: str,
    policy: ServiceClientPolicy,
) -> TenantContext:
    """Derive a validated :class:`TenantContext` from an authenticated policy."""
    raw_tenant = policy.tenant_id or client_service_id
    tenant_id = validate_tenant_slug(raw_tenant)
    roles: frozenset[TenantRole] = frozenset(policy.roles or ["operator"])
    return TenantContext(
        tenant_id=tenant_id,
        principal_id=client_service_id,
        roles=roles,
        policy=policy,
    )


class ServiceClientRegistry(BaseModel):
    """Registry of externally authenticated hosted-service clients."""

    model_config = ConfigDict(extra="forbid")

    clients: dict[str, ServiceClientPolicy] = Field(default_factory=dict)


def load_client_registry(path: Path) -> dict[str, ServiceClientPolicy]:
    """Load client auth and policy configuration from a TOML file."""
    if not path.is_file():
        return {}

    with path.open("rb") as handle:
        raw = tomllib.load(handle)
    return ServiceClientRegistry.model_validate(raw).clients
