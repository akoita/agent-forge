"""Managed multi-agent control plane service with multi-tenant isolation.

Handles versioned system registration, canary deployment and rollback, RBAC
authorization, tenant egress/secret/quota enforcement, host-brokered secret
leases, isolated per-tenant workspaces, and durable restart-safe dispatch.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.sandbox.egress_proxy import validate_egress_domain
from agent_forge_cloud.service.control_plane_models import (
    ControlPlaneEventResponse,
    ControlPlaneEventsResponse,
    SystemDeploymentResponse,
    SystemDeployRequest,
    SystemDispatchRequest,
    SystemExecutionResponse,
    SystemListResponse,
    SystemRevisionSummary,
    TenantQuotaUsageResponse,
)
from agent_forge_cloud.service.control_plane_store import (
    ControlPlaneEventRecord,
    ControlPlaneStore,
    SystemDeploymentRecord,
    SystemExecutionRecord,
    SystemRevisionRecord,
)
from agent_forge_cloud.service.secrets_broker import (
    HostSecretBroker,
    SecretLease,
    SecretPolicyError,
)
from agent_forge_cloud.service.security import TenantContext, has_role, validate_tenant_slug
from agent_forge_cloud.systems.schema import (
    MultiAgentSystemSpec,
    dump_system_yaml,
    parse_system_yaml,
    spec_digest,
)
from agent_forge_cloud.systems.simulator import SIMULATION_NOTICE, simulate_system
from agent_forge_cloud.systems.validator import validate_system

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping
    from pathlib import Path

    from agent_forge_cloud.service.security import TenantRole

    ExecutorFn = Callable[
        [
            SystemExecutionRecord,
            MultiAgentSystemSpec,
            Path,
            list[SecretLease],
            dict[str, str],
        ],
        Awaitable[dict[str, Any]],
    ]

_logger = logging.getLogger(__name__)


class ControlPlaneError(Exception):
    """Base structured exception raised by :class:`ControlPlaneService`."""

    def __init__(self, *, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class PermissionDeniedError(ControlPlaneError):
    """Raised when an authenticated tenant principal lacks an RBAC role."""

    def __init__(self, message: str) -> None:
        super().__init__(status_code=403, code="unauthorized", message=message)


class QuotaExceededError(ControlPlaneError):
    """Raised when a tenant exceeds systems, concurrency, token, or spend caps."""

    def __init__(self, message: str) -> None:
        super().__init__(status_code=429, code="quota_exceeded", message=message)


class PolicyViolationError(ControlPlaneError):
    """Raised when a system manifest violates topology, secret, or egress rules."""

    def __init__(self, message: str) -> None:
        super().__init__(status_code=422, code="policy_denied", message=message)


class NotFoundError(ControlPlaneError):
    """Raised when a requested system, revision, or execution does not exist."""

    def __init__(self, message: str) -> None:
        super().__init__(status_code=404, code="invalid_request", message=message)


class ConflictError(ControlPlaneError):
    """Raised on deployment state conflicts or idempotency payload mismatches."""

    def __init__(self, message: str) -> None:
        super().__init__(status_code=409, code="invalid_request", message=message)


def _revision_to_summary(rev: SystemRevisionRecord) -> SystemRevisionSummary:
    return SystemRevisionSummary(
        revision_id=rev.revision_id,
        tenant_id=rev.tenant_id,
        system_name=rev.system_name,
        revision_number=rev.revision_number,
        spec_digest=rev.spec_digest,
        status=rev.status,
        created_by=rev.created_by,
        created_at=rev.created_at.isoformat(),
        notes=rev.notes,
    )


def _execution_to_response(rec: SystemExecutionRecord) -> SystemExecutionResponse:
    result_payload: dict[str, Any] | None = None
    if rec.result_json:
        with contextlib.suppress(ValueError):
            parsed = json.loads(rec.result_json)
            if isinstance(parsed, dict):
                result_payload = parsed
    err_msg: str | None = None
    if rec.error_json:
        try:
            err_data = json.loads(rec.error_json)
            err_msg = str(err_data.get("message", rec.error_json))
        except ValueError:
            err_msg = rec.error_json
    return SystemExecutionResponse(
        execution_id=rec.execution_id,
        tenant_id=rec.tenant_id,
        system_name=rec.system_name,
        revision_id=rec.revision_id,
        revision_number=rec.revision_number,
        track=rec.track,
        goal=rec.goal,
        status=rec.status,
        dispatch_state=rec.dispatch_state,
        attempt=rec.attempt,
        dry_run=rec.dry_run,
        workspace_dir=str(rec.workspace_dir),
        estimated_tokens=rec.estimated_tokens,
        estimated_cost_usd=rec.estimated_cost_usd,
        created_by=rec.created_by,
        created_at=rec.created_at.isoformat(),
        started_at=rec.started_at.isoformat() if rec.started_at else None,
        completed_at=rec.completed_at.isoformat() if rec.completed_at else None,
        error=err_msg,
        result=result_payload,
        simulated=bool(result_payload and result_payload.get("simulated")),
        outcome=_result_outcome(result_payload),
    )


def _result_outcome(result_payload: dict[str, Any] | None) -> str | None:
    if result_payload is None:
        return None
    outcome = result_payload.get("outcome")
    if isinstance(outcome, str):
        return outcome
    if result_payload.get("simulated"):
        return "simulated"
    return None


def _event_to_response(evt: ControlPlaneEventRecord) -> ControlPlaneEventResponse:
    detail: dict[str, Any] = {}
    if evt.detail_json:
        with contextlib.suppress(ValueError):
            parsed = json.loads(evt.detail_json)
            if isinstance(parsed, dict):
                detail = parsed
    return ControlPlaneEventResponse(
        event_id=evt.event_id,
        tenant_id=evt.tenant_id,
        action=evt.action,
        resource_type=evt.resource_type,
        resource_id=evt.resource_id,
        actor=evt.actor,
        outcome=evt.outcome,
        detail=detail,
        created_at=evt.created_at.isoformat(),
    )


def _parse_deploy_spec(request: SystemDeployRequest) -> tuple[MultiAgentSystemSpec, str]:
    if request.spec_yaml is not None and request.spec is not None:
        msg = "Provide either spec_yaml or spec, not both."
        raise PolicyViolationError(msg)
    try:
        if request.spec_yaml is not None:
            spec = parse_system_yaml(request.spec_yaml)
            return spec, request.spec_yaml
        if request.spec is not None:
            spec = MultiAgentSystemSpec.model_validate(request.spec)
            return spec, dump_system_yaml(spec)
    except Exception as exc:
        raise PolicyViolationError(f"Invalid system manifest: {exc}") from exc
    raise PolicyViolationError("Either spec_yaml or spec must be provided.")


def _compute_dispatch_fingerprint(
    *,
    system_name: str,
    track: str,
    goal: str,
    dry_run: bool,
) -> str:
    payload = {
        "system_name": system_name,
        "track": track,
        "goal": goal,
        "dry_run": dry_run,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class ControlPlaneService:
    """Orchestrates versioned multi-agent deployments, isolation, and durable runs."""

    def __init__(
        self,
        *,
        service_root: Path,
        lease_ttl_seconds: float = 30.0,
        worker_id: str | None = None,
        secret_broker: HostSecretBroker | None = None,
        executor_fn: ExecutorFn | None = None,
        start_worker: bool = True,
    ) -> None:
        self._service_root = service_root.resolve()
        self._lease_ttl_seconds = max(0.5, lease_ttl_seconds)
        self._worker_id = worker_id or f"cp-{uuid.uuid4().hex[:8]}"
        self._store = ControlPlaneStore(self._service_root / "control_plane.db")
        self._secret_broker = secret_broker or HostSecretBroker()
        self._executor_fn = executor_fn
        self._start_worker = start_worker
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._stop_event = asyncio.Event()
        self._worker_task: asyncio.Task[None] | None = None
        self._tenant_secret_allowlists: dict[str, tuple[str, ...]] = {}

    @property
    def store(self) -> ControlPlaneStore:
        """Expose the underlying durable SQLite store for lifecycle inspection."""
        return self._store

    @property
    def secret_broker(self) -> HostSecretBroker:
        """Expose the host-only secret broker."""
        return self._secret_broker

    async def start(self) -> None:
        """Initialize persistence, recover incomplete runs, and start the dispatcher loop."""
        self._store.initialize()
        self._stop_event.clear()
        await self.recover_executions(reclaim_all_running=False)
        if self._start_worker and self._worker_task is None:
            self._worker_task = asyncio.create_task(self._worker_loop())

    async def stop(self) -> None:
        """Gracefully stop the background dispatch worker."""
        self._stop_event.set()
        if self._worker_task is not None:
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None

    async def recover_executions(self, *, reclaim_all_running: bool = False) -> list[str]:
        """Re-enqueue accepted, queued, or expired-lease executions across restarts."""
        recovered: list[str] = []
        for row in self._store.list_recoverable(reclaim_all_running=reclaim_all_running):
            requeued = self._store.requeue_for_recovery(
                row.execution_id, expected_attempt=row.attempt
            )
            if requeued:
                recovered.append(row.execution_id)
                await self._queue.put(row.execution_id)
        return recovered

    def _require_role(self, ctx: TenantContext, required: TenantRole, action: str) -> None:
        if has_role(ctx, required):
            return
        self._store.record_event(
            tenant_id=ctx.tenant_id,
            action=action,
            resource_type="rbac",
            resource_id=required,
            actor=ctx.principal_id,
            outcome="denied",
            detail={"required_role": required, "granted_roles": sorted(ctx.roles)},
        )
        msg = f"Role '{required}' is required for {action}."
        raise PermissionDeniedError(msg)

    def _resolve_tenant_workspace(self, tenant_id: str, execution_id: str) -> Path:
        safe_tenant = validate_tenant_slug(tenant_id)
        tenant_root = (self._service_root / "tenants" / safe_tenant / "workspaces").resolve()
        tenant_root.mkdir(parents=True, exist_ok=True)
        workspace = (tenant_root / execution_id).resolve()
        if not workspace.is_relative_to(tenant_root):
            msg = f"Workspace path escapes tenant root: {workspace}"
            raise PolicyViolationError(msg)
        workspace.mkdir(parents=True, exist_ok=True)
        return workspace

    def _enforce_tenant_spec_policies(
        self,
        ctx: TenantContext,
        spec: MultiAgentSystemSpec,
    ) -> None:
        report = validate_system(spec)
        if not report.valid:
            first = report.errors[0]
            raise PolicyViolationError(f"[{first.code}] {first.path}: {first.message}")

        allowed_secrets = tuple(ctx.policy.allowed_secret_env_vars) if ctx.policy else ()
        try:
            self._secret_broker.validate_system_secrets(spec, allowed_env_vars=allowed_secrets)
        except SecretPolicyError as exc:
            raise PolicyViolationError(str(exc)) from exc

        tenant_egress = (
            {d.strip().lower() for d in ctx.policy.allowed_egress_domains if d.strip()}
            if ctx.policy is not None
            else set()
        )
        for agent in spec.agents:
            if not agent.sandbox.network_enabled:
                continue
            self._validate_agent_egress(
                agent.id, agent.sandbox.allowed_egress_domains, tenant_egress
            )

    def _validate_agent_egress(
        self,
        agent_id: str,
        agent_domains: list[str],
        tenant_egress: set[str],
    ) -> None:
        if tenant_egress and not agent_domains:
            msg = (
                f"Agent '{agent_id}' enables network_enabled=True without explicit "
                "allowed_egress_domains under a restricted tenant egress policy."
            )
            raise PolicyViolationError(msg)
        for domain in agent_domains:
            try:
                normalized = validate_egress_domain(domain)
            except ValueError as exc:
                raise PolicyViolationError(str(exc)) from exc
            if tenant_egress and normalized not in tenant_egress:
                msg = (
                    f"Agent '{agent_id}' egress domain '{normalized}' is not permitted "
                    "by tenant allowed_egress_domains."
                )
                raise PolicyViolationError(msg)

    def _enforce_tenant_quotas(self, ctx: TenantContext, spec: MultiAgentSystemSpec) -> None:
        if ctx.policy is None:
            return
        since = datetime.now(UTC) - timedelta(days=1)
        usage = self._store.get_tenant_usage(ctx.tenant_id, since=since)
        if usage.active_executions >= ctx.policy.max_concurrent_system_runs:
            msg = (
                f"Tenant '{ctx.tenant_id}' reached max_concurrent_system_runs "
                f"({ctx.policy.max_concurrent_system_runs})."
            )
            self._record_quota_denial(ctx, spec.metadata.name, msg)
            raise QuotaExceededError(msg)
        projected_tokens = usage.daily_tokens + spec.budgets.max_total_tokens
        if projected_tokens > ctx.policy.max_daily_tokens:
            msg = (
                f"Tenant '{ctx.tenant_id}' daily token quota exceeded "
                f"({projected_tokens} > {ctx.policy.max_daily_tokens})."
            )
            self._record_quota_denial(ctx, spec.metadata.name, msg)
            raise QuotaExceededError(msg)
        estimated_cost = float(spec.budgets.max_total_cost_usd or 0.0)
        projected_spend = usage.daily_spend_usd + estimated_cost
        if projected_spend > ctx.policy.max_daily_spend_usd:
            msg = (
                f"Tenant '{ctx.tenant_id}' daily spend quota exceeded "
                f"(${projected_spend:.2f} > ${ctx.policy.max_daily_spend_usd:.2f})."
            )
            self._record_quota_denial(ctx, spec.metadata.name, msg)
            raise QuotaExceededError(msg)

    def _record_quota_denial(self, ctx: TenantContext, system_name: str, msg: str) -> None:
        self._store.record_event(
            tenant_id=ctx.tenant_id,
            action="system.quota_denied",
            resource_type="system",
            resource_id=system_name,
            actor=ctx.principal_id,
            outcome="denied",
            detail={"reason": msg},
        )

    def _build_deployment_response(self, dep: SystemDeploymentRecord) -> SystemDeploymentResponse:
        stable = self._store.get_revision(dep.stable_revision_id, tenant_id=dep.tenant_id)
        if stable is None:
            raise NotFoundError(f"Stable revision missing for '{dep.system_name}'.")
        canary: SystemRevisionSummary | None = None
        if dep.canary_revision_id is not None:
            canary_rec = self._store.get_revision(dep.canary_revision_id, tenant_id=dep.tenant_id)
            if canary_rec is not None:
                canary = _revision_to_summary(canary_rec)
        return SystemDeploymentResponse(
            tenant_id=dep.tenant_id,
            system_name=dep.system_name,
            stable_revision=_revision_to_summary(stable),
            canary_revision=canary,
            canary_weight=dep.canary_weight,
            previous_stable_revision_id=dep.previous_stable_revision_id,
            updated_by=dep.updated_by,
            updated_at=dep.updated_at.isoformat(),
        )

    def deploy_system(
        self,
        ctx: TenantContext,
        request: SystemDeployRequest,
    ) -> SystemDeploymentResponse:
        """Validate, enforce policies/quotas, and deploy an immutable system revision."""
        self._require_role(ctx, "deployer", "system.deploy")
        spec, raw_yaml = _parse_deploy_spec(request)
        self._enforce_tenant_spec_policies(ctx, spec)

        existing = self._store.get_deployment(ctx.tenant_id, spec.metadata.name)
        if existing is None and ctx.policy is not None:
            count = self._store.count_tenant_systems(ctx.tenant_id)
            if count >= ctx.policy.max_systems:
                msg = f"Tenant '{ctx.tenant_id}' reached max_systems ({ctx.policy.max_systems})."
                self._record_quota_denial(ctx, spec.metadata.name, msg)
                raise QuotaExceededError(msg)

        digest = spec_digest(spec)
        spec_json = json.dumps(spec.model_dump(mode="json"), sort_keys=True)
        try:
            rev, dep = self._store.deploy_revision(
                tenant_id=ctx.tenant_id,
                system_name=spec.metadata.name,
                spec_digest=digest,
                spec_yaml=raw_yaml,
                spec_json=spec_json,
                strategy=request.strategy,
                canary_weight=request.canary_weight,
                actor=ctx.principal_id,
                notes=request.notes,
            )
        except ValueError as exc:
            raise ConflictError(str(exc)) from exc

        self._store.record_event(
            tenant_id=ctx.tenant_id,
            action="system.deploy",
            resource_type="revision",
            resource_id=rev.revision_id,
            actor=ctx.principal_id,
            outcome="success",
            detail={
                "system_name": spec.metadata.name,
                "revision_number": rev.revision_number,
                "strategy": request.strategy,
                "canary_weight": dep.canary_weight,
            },
        )
        return self._build_deployment_response(dep)

    def list_systems(self, ctx: TenantContext) -> SystemListResponse:
        """List all deployed systems owned by the authenticated tenant."""
        self._require_role(ctx, "viewer", "system.list")
        deployments = self._store.list_deployments(ctx.tenant_id)
        return SystemListResponse(
            tenant_id=ctx.tenant_id,
            systems=[self._build_deployment_response(dep) for dep in deployments],
        )

    def get_system(self, ctx: TenantContext, system_name: str) -> SystemDeploymentResponse:
        """Fetch deployment state for *system_name* scoped to the authenticated tenant."""
        self._require_role(ctx, "viewer", "system.get")
        dep = self._store.get_deployment(ctx.tenant_id, system_name)
        if dep is None:
            raise NotFoundError(f"System '{system_name}' not found.")
        return self._build_deployment_response(dep)

    def list_revisions(
        self,
        ctx: TenantContext,
        system_name: str,
    ) -> list[SystemRevisionSummary]:
        """List immutable revisions for *system_name* owned by the authenticated tenant."""
        self._require_role(ctx, "viewer", "system.revisions")
        dep = self._store.get_deployment(ctx.tenant_id, system_name)
        if dep is None:
            raise NotFoundError(f"System '{system_name}' not found.")
        return [
            _revision_to_summary(r) for r in self._store.list_revisions(ctx.tenant_id, system_name)
        ]

    def promote_system(
        self,
        ctx: TenantContext,
        system_name: str,
        *,
        notes: str = "",
    ) -> SystemDeploymentResponse:
        """Promote the active canary revision for *system_name* to stable."""
        self._require_role(ctx, "deployer", "system.promote")
        try:
            dep = self._store.promote_canary(
                tenant_id=ctx.tenant_id,
                system_name=system_name,
                actor=ctx.principal_id,
            )
        except LookupError as exc:
            raise NotFoundError(str(exc)) from exc
        except ValueError as exc:
            raise ConflictError(str(exc)) from exc

        self._store.record_event(
            tenant_id=ctx.tenant_id,
            action="system.promote",
            resource_type="system",
            resource_id=system_name,
            actor=ctx.principal_id,
            outcome="success",
            detail={"stable_revision_id": dep.stable_revision_id, "notes": notes},
        )
        return self._build_deployment_response(dep)

    def rollback_system(
        self,
        ctx: TenantContext,
        system_name: str,
        *,
        target_revision: int | None = None,
        notes: str = "",
    ) -> SystemDeploymentResponse:
        """Roll back *system_name* immediately to a prior stable revision."""
        self._require_role(ctx, "deployer", "system.rollback")
        try:
            dep = self._store.rollback_deployment(
                tenant_id=ctx.tenant_id,
                system_name=system_name,
                target_revision_number=target_revision,
                actor=ctx.principal_id,
            )
        except LookupError as exc:
            raise NotFoundError(str(exc)) from exc
        except ValueError as exc:
            raise ConflictError(str(exc)) from exc

        self._store.record_event(
            tenant_id=ctx.tenant_id,
            action="system.rollback",
            resource_type="system",
            resource_id=system_name,
            actor=ctx.principal_id,
            outcome="success",
            detail={
                "stable_revision_id": dep.stable_revision_id,
                "target_revision": target_revision,
                "notes": notes,
            },
        )
        return self._build_deployment_response(dep)

    def _select_revision_for_dispatch(
        self,
        dep: SystemDeploymentRecord,
        *,
        track: Literal["stable", "canary"] | None,
        routing_key: str,
    ) -> tuple[str, Literal["stable", "canary"]]:
        if track == "stable":
            return dep.stable_revision_id, "stable"
        if track == "canary":
            if dep.canary_revision_id is None:
                msg = f"System '{dep.system_name}' has no active canary revision."
                raise ConflictError(msg)
            return dep.canary_revision_id, "canary"
        if dep.canary_revision_id is not None and dep.canary_weight > 0:
            bucket = int(hashlib.sha256(routing_key.encode("utf-8")).hexdigest()[:8], 16) % 100
            if bucket < dep.canary_weight:
                return dep.canary_revision_id, "canary"
        return dep.stable_revision_id, "stable"

    async def dispatch_execution(
        self,
        ctx: TenantContext,
        system_name: str,
        request: SystemDispatchRequest,
        *,
        idempotency_key: str | None = None,
    ) -> SystemExecutionResponse:
        """Persist and enqueue a durable tenant-isolated execution against *system_name*."""
        self._require_role(ctx, "operator", "system.dispatch")
        dep = self._store.get_deployment(ctx.tenant_id, system_name)
        if dep is None:
            raise NotFoundError(f"System '{system_name}' not found.")

        effective_key = idempotency_key if idempotency_key is not None else request.idempotency_key
        fingerprint = _compute_dispatch_fingerprint(
            system_name=system_name,
            track=request.track or "auto",
            goal=request.goal,
            dry_run=request.dry_run,
        )
        if effective_key:
            try:
                existing, created = self._lookup_or_conflict(
                    tenant_id=ctx.tenant_id,
                    idempotency_key=effective_key,
                    fingerprint=fingerprint,
                )
            except ValueError as exc:
                raise ConflictError(str(exc)) from exc
            if existing is not None and not created:
                return _execution_to_response(existing)

        rev_id, chosen_track = self._select_revision_for_dispatch(
            dep,
            track=request.track,
            routing_key=request.routing_key or effective_key or uuid.uuid4().hex,
        )
        rev = self._store.get_revision(rev_id, tenant_id=ctx.tenant_id)
        if rev is None:
            raise NotFoundError(f"Selected revision '{rev_id}' not found.")
        spec = MultiAgentSystemSpec.model_validate(json.loads(rev.spec_json))
        self._enforce_tenant_spec_policies(ctx, spec)
        self._enforce_tenant_quotas(ctx, spec)

        if ctx.policy is not None and ctx.policy.allowed_secret_env_vars:
            self._tenant_secret_allowlists[ctx.tenant_id] = tuple(
                ctx.policy.allowed_secret_env_vars
            )

        execution_id = f"exec-{uuid.uuid4().hex[:12]}"
        workspace = self._resolve_tenant_workspace(ctx.tenant_id, execution_id)
        try:
            rec, created = self._store.create_or_get_execution(
                execution_id=execution_id,
                tenant_id=ctx.tenant_id,
                system_name=system_name,
                revision_id=rev.revision_id,
                revision_number=rev.revision_number,
                track=chosen_track,
                goal=request.goal,
                idempotency_key=effective_key,
                request_fingerprint=fingerprint,
                workspace_dir=workspace,
                estimated_tokens=spec.budgets.max_total_tokens,
                estimated_cost_usd=float(spec.budgets.max_total_cost_usd or 0.0),
                dry_run=request.dry_run,
                created_by=ctx.principal_id,
            )
        except Exception as exc:
            raise ConflictError(str(exc)) from exc

        if created:
            self._store.mark_dispatched(rec.execution_id)
            self._store.record_event(
                tenant_id=ctx.tenant_id,
                action="system.dispatch",
                resource_type="execution",
                resource_id=rec.execution_id,
                actor=ctx.principal_id,
                outcome="accepted",
                detail={
                    "system_name": system_name,
                    "revision_number": rev.revision_number,
                    "track": chosen_track,
                },
            )
            await self._queue.put(rec.execution_id)
            rec = self._store.get_execution(rec.execution_id, tenant_id=ctx.tenant_id) or rec
        return _execution_to_response(rec)

    def _lookup_or_conflict(
        self,
        *,
        tenant_id: str,
        idempotency_key: str,
        fingerprint: str,
    ) -> tuple[SystemExecutionRecord | None, bool]:
        for item in self._store.list_executions(tenant_id, limit=500):
            if item.idempotency_key == idempotency_key:
                if item.request_fingerprint != fingerprint:
                    msg = "idempotency key already used with a different dispatch payload"
                    raise ValueError(msg)
                return item, False
        return None, True

    def get_execution(self, ctx: TenantContext, execution_id: str) -> SystemExecutionResponse:
        """Fetch status/result of *execution_id* strictly scoped to the tenant."""
        self._require_role(ctx, "viewer", "system.execution.get")
        rec = self._store.get_execution(execution_id, tenant_id=ctx.tenant_id)
        if rec is None:
            raise NotFoundError(f"Execution '{execution_id}' not found.")
        return _execution_to_response(rec)

    def cancel_execution(self, ctx: TenantContext, execution_id: str) -> SystemExecutionResponse:
        """Cancel a non-terminal execution strictly scoped to the tenant."""
        self._require_role(ctx, "operator", "system.execution.cancel")
        err_json = json.dumps({"message": "Cancelled by tenant operator"})
        rec, transitioned = self._store.cancel_execution(
            execution_id,
            tenant_id=ctx.tenant_id,
            error_json=err_json,
        )
        if rec is None:
            raise NotFoundError(f"Execution '{execution_id}' not found.")
        if transitioned:
            self._secret_broker.revoke_execution_leases(execution_id)
            self._store.record_event(
                tenant_id=ctx.tenant_id,
                action="system.execution.cancel",
                resource_type="execution",
                resource_id=execution_id,
                actor=ctx.principal_id,
                outcome="cancelled",
            )
        return _execution_to_response(rec)

    def list_events(self, ctx: TenantContext, *, limit: int = 50) -> ControlPlaneEventsResponse:
        """Return recent control-plane governance events for the authenticated tenant."""
        self._require_role(ctx, "viewer", "control_plane.events")
        events = self._store.list_events(ctx.tenant_id, limit=limit)
        return ControlPlaneEventsResponse(
            tenant_id=ctx.tenant_id,
            events=[_event_to_response(e) for e in events],
        )

    def get_quota_usage(self, ctx: TenantContext) -> TenantQuotaUsageResponse:
        """Return active concurrency and daily usage metrics for the tenant."""
        self._require_role(ctx, "viewer", "control_plane.usage")
        usage = self._store.get_tenant_usage(
            ctx.tenant_id,
            since=datetime.now(UTC) - timedelta(days=1),
        )
        return TenantQuotaUsageResponse(
            tenant_id=ctx.tenant_id,
            systems_count=usage.systems_count,
            active_executions=usage.active_executions,
            daily_tokens=usage.daily_tokens,
            daily_spend_usd=usage.daily_spend_usd,
        )

    async def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                execution_id = await asyncio.wait_for(self._queue.get(), timeout=0.2)
            except TimeoutError:
                continue
            try:
                await self.execute_once(execution_id)
            finally:
                self._queue.task_done()

    async def execute_once(self, execution_id: str) -> bool:
        """Claim a distributed lease and execute one queued/recovered system dispatch."""
        lease = self._store.try_claim_lease(
            execution_id,
            worker_id=self._worker_id,
            lease_ttl_seconds=self._lease_ttl_seconds,
        )
        if lease is None:
            return False

        rec = self._store.get_execution(execution_id)
        if rec is None:
            return False
        rev = self._store.get_revision(rec.revision_id, tenant_id=rec.tenant_id)
        if rev is None:
            self._store.finalize_execution(
                execution_id,
                lease_token=lease.lease_token,
                status="failed",
                error_json=json.dumps({"message": f"Revision missing: {rec.revision_id}"}),
            )
            return False

        spec = MultiAgentSystemSpec.model_validate(json.loads(rev.spec_json))
        run_task: asyncio.Task[dict[str, Any]] | None = None
        lease_lost = asyncio.Event()
        renewal_task = asyncio.create_task(
            self._renew_loop(execution_id, lease.lease_token, lambda: run_task, lease_lost)
        )
        try:
            allowed_env = self._tenant_secret_allowlists.get(rec.tenant_id, ())
            leases = self._secret_broker.issue_execution_leases(
                spec,
                tenant_id=rec.tenant_id,
                execution_id=execution_id,
                allowed_env_vars=allowed_env,
                ttl_seconds=max(60.0, self._lease_ttl_seconds * 4),
            )
            worker_env = self._secret_broker.build_sanitized_worker_env(spec, os.environ)
            if self._executor_fn is not None:
                run_task = asyncio.ensure_future(
                    self._executor_fn(rec, spec, rec.workspace_dir, leases, worker_env)
                )
            else:
                run_task = asyncio.create_task(self._default_execute(rec, spec, leases, worker_env))
            try:
                result = await run_task
            except asyncio.CancelledError:
                if not lease_lost.is_set():
                    raise
                # The lease was lost (cancelled by a tenant or reclaimed): stop quietly.
                _logger.info("Control-plane execution %s stopped: lease lost", execution_id)
                return False
            usage = result.get("usage") if isinstance(result, dict) else None
            if isinstance(usage, dict):
                self._store.record_execution_usage(
                    execution_id,
                    tokens=int(usage.get("tokens") or 0),
                    cost_usd=float(usage.get("cost_usd") or 0.0),
                )
            self._store.finalize_execution(
                execution_id,
                lease_token=lease.lease_token,
                status="completed",
                result_json=json.dumps(result, sort_keys=True),
            )
            self._store.record_event(
                tenant_id=rec.tenant_id,
                action="system.execution.completed",
                resource_type="execution",
                resource_id=execution_id,
                actor=self._worker_id,
                outcome="completed",
                detail={"revision_number": rec.revision_number, "track": rec.track},
            )
            return True
        except Exception as exc:  # noqa: BLE001
            _logger.warning("Control-plane execution %s failed: %s", execution_id, exc)
            self._store.finalize_execution(
                execution_id,
                lease_token=lease.lease_token,
                status="failed",
                error_json=json.dumps({"message": str(exc)}),
            )
            self._store.record_event(
                tenant_id=rec.tenant_id,
                action="system.execution.failed",
                resource_type="execution",
                resource_id=execution_id,
                actor=self._worker_id,
                outcome="failed",
                detail={"error": str(exc)},
            )
            return False
        finally:
            self._secret_broker.revoke_execution_leases(execution_id)
            renewal_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await renewal_task

    async def _renew_loop(
        self,
        execution_id: str,
        lease_token: str,
        current_run: Callable[[], asyncio.Task[Any] | None] = lambda: None,
        lease_lost: asyncio.Event | None = None,
    ) -> None:
        """Keep the lease alive; once it is lost (cancel or reclaim), stop the run."""
        interval = max(0.1, self._lease_ttl_seconds / 3.0)
        while not self._stop_event.is_set():
            await asyncio.sleep(interval)
            renewed = self._store.renew_lease(
                execution_id,
                lease_token=lease_token,
                lease_ttl_seconds=self._lease_ttl_seconds,
            )
            if not renewed:
                if lease_lost is not None:
                    lease_lost.set()
                task = current_run()
                if task is not None and not task.done():
                    task.cancel()
                return

    async def _default_execute(
        self,
        rec: SystemExecutionRecord,
        spec: MultiAgentSystemSpec,
        leases: list[SecretLease],
        sanitized_env: Mapping[str, str],
    ) -> dict[str, Any]:
        rec.workspace_dir.mkdir(parents=True, exist_ok=True)
        report = await simulate_system(
            spec,
            goal=rec.goal,
            repo_path=rec.workspace_dir,
            dry_run=rec.dry_run,
        )
        payload = report.to_dict()
        if report.simulated:
            payload["notice"] = SIMULATION_NOTICE
            _logger.warning(
                "Control-plane execution %s ran on the stub simulator; "
                "configure an executor_fn for real execution.",
                rec.execution_id,
            )
        payload["secret_leases"] = [lease.to_public_dict() for lease in leases]
        payload["sanitized_env_key_count"] = len(sanitized_env)
        return payload


__all__ = [
    "ConflictError",
    "ControlPlaneError",
    "ControlPlaneService",
    "NotFoundError",
    "PermissionDeniedError",
    "PolicyViolationError",
    "QuotaExceededError",
]
