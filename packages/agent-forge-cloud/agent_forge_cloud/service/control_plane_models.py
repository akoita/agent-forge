"""Pydantic request and response models for the managed multi-agent control plane."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DeployStrategy = Literal["replace", "canary"]
DispatchTrack = Literal["stable", "canary"]


class SystemDeployRequest(BaseModel):
    """Request payload for deploying or updating a declarative system revision."""

    model_config = ConfigDict(extra="forbid")

    spec_yaml: str | None = None
    spec: dict[str, Any] | None = None
    strategy: DeployStrategy = "replace"
    canary_weight: int = Field(default=10, ge=0, le=99)
    notes: str = ""


class SystemPromoteRequest(BaseModel):
    """Request payload for promoting an active canary revision to stable."""

    model_config = ConfigDict(extra="forbid")

    notes: str = ""


class SystemRollbackRequest(BaseModel):
    """Request payload for rolling back a system deployment."""

    model_config = ConfigDict(extra="forbid")

    target_revision: int | None = Field(default=None, ge=1)
    notes: str = ""


class SystemDispatchRequest(BaseModel):
    """Request payload for dispatching a goal execution against a deployed system."""

    model_config = ConfigDict(extra="forbid")

    goal: str = Field(min_length=1)
    track: DispatchTrack | None = None
    routing_key: str = ""
    dry_run: bool = True
    idempotency_key: str | None = None


class SystemRevisionSummary(BaseModel):
    """Immutable snapshot metadata for a registered system revision."""

    model_config = ConfigDict(extra="forbid")

    revision_id: str
    tenant_id: str
    system_name: str
    revision_number: int
    spec_digest: str
    status: str
    created_by: str
    created_at: str
    notes: str = ""


class SystemDeploymentResponse(BaseModel):
    """Active deployment state and revision pointers for a system."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    system_name: str
    stable_revision: SystemRevisionSummary
    canary_revision: SystemRevisionSummary | None = None
    canary_weight: int = 0
    previous_stable_revision_id: str | None = None
    updated_by: str
    updated_at: str


class SystemListResponse(BaseModel):
    """Paginated/filtered list of systems belonging to the authenticated tenant."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    systems: list[SystemDeploymentResponse] = Field(default_factory=list)


class SystemExecutionResponse(BaseModel):
    """Status and optional execution report for a dispatched system run."""

    model_config = ConfigDict(extra="forbid")

    execution_id: str
    tenant_id: str
    system_name: str
    revision_id: str
    revision_number: int
    track: str
    goal: str
    status: str
    dispatch_state: str
    attempt: int
    dry_run: bool
    workspace_dir: str
    estimated_tokens: int
    estimated_cost_usd: float
    created_by: str
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None
    error: str | None = None
    result: dict[str, Any] | None = None
    simulated: bool = Field(
        default=False,
        description=(
            "True when the stub simulator executed the run: no model was called "
            "and nothing was verified."
        ),
    )
    outcome: str | None = Field(
        default=None,
        description="Result outcome once complete: 'verified', 'simulated' or 'failed'.",
    )


class TenantQuotaUsageResponse(BaseModel):
    """Current active concurrency and daily usage totals for a tenant."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    systems_count: int
    active_executions: int
    daily_tokens: int
    daily_spend_usd: float


class ControlPlaneEventResponse(BaseModel):
    """Immutable control-plane governance event record."""

    model_config = ConfigDict(extra="forbid")

    event_id: str
    tenant_id: str
    action: str
    resource_type: str
    resource_id: str
    actor: str
    outcome: str
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class ControlPlaneEventsResponse(BaseModel):
    """List of recent governance events scoped to the authenticated tenant."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    events: list[ControlPlaneEventResponse] = Field(default_factory=list)


class CanaryCheckResponse(BaseModel):
    """Structured result emitted by ``scripts/canary_control_plane.py``."""

    model_config = ConfigDict(extra="forbid")

    healthy: bool
    tenant_id: str
    system_name: str
    stable_revision_after_rollback: int
    promoted_revision: int
    execution_id: str
    steps_verified: list[str] = Field(default_factory=list)


__all__ = [
    "CanaryCheckResponse",
    "ControlPlaneEventResponse",
    "ControlPlaneEventsResponse",
    "DeployStrategy",
    "DispatchTrack",
    "SystemDeployRequest",
    "SystemDeploymentResponse",
    "SystemDispatchRequest",
    "SystemExecutionResponse",
    "SystemListResponse",
    "SystemPromoteRequest",
    "SystemRevisionSummary",
    "SystemRollbackRequest",
    "TenantQuotaUsageResponse",
]
