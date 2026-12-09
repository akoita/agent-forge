"""FastAPI router exposing the managed multi-agent control plane endpoints."""

from __future__ import annotations

from typing import TYPE_CHECKING, NoReturn

from fastapi import APIRouter, HTTPException, Request

from agent_forge_cloud.service.control_plane import ControlPlaneError, ControlPlaneService
from agent_forge_cloud.service.control_plane_models import (
    ControlPlaneEventsResponse,
    SystemDeploymentResponse,
    SystemDeployRequest,
    SystemDispatchRequest,
    SystemExecutionResponse,
    SystemListResponse,
    SystemPromoteRequest,
    SystemRevisionSummary,
    SystemRollbackRequest,
    TenantQuotaUsageResponse,
)
from agent_forge_cloud.service.models import ErrorResponse, RunError
from agent_forge_cloud.service.security import (
    TenantContext,
    tenant_context_from_policy,
    validate_tenant_slug,
)

if TYPE_CHECKING:
    from agent_forge_cloud.service.app import HostedRunService


def _raise_http(exc: ControlPlaneError) -> NoReturn:
    error = ErrorResponse(
        error=RunError(
            code=exc.code,  # type: ignore[arg-type]
            message=exc.message,
            retryable=exc.status_code in {429, 503},
        )
    )
    raise HTTPException(status_code=exc.status_code, detail=error.model_dump()) from exc


def _resolve_tenant_context(
    service: HostedRunService,
    http_request: Request,
) -> TenantContext:
    headers = dict(http_request.headers)
    forwarded_for = http_request.headers.get("x-forwarded-for")
    origin = (
        forwarded_for.split(",", 1)[0].strip() or None
        if forwarded_for
        else (http_request.client.host if http_request.client is not None else None)
    )
    client_service_id, policy = service._authenticate_headers(
        headers,
        request_origin=origin,
        user_agent=http_request.headers.get("user-agent"),
    )
    if client_service_id is not None and policy is not None:
        # Never trust unauthenticated tenant headers when service auth is enabled.
        return tenant_context_from_policy(client_service_id, policy)

    raw_tenant = http_request.headers.get("x-agent-forge-tenant") or "default"
    try:
        tenant_id = validate_tenant_slug(raw_tenant)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return TenantContext(
        tenant_id=tenant_id,
        principal_id="local-dev",
        roles=frozenset({"admin"}),
        policy=None,
    )


def _register_system_read_routes(
    router: APIRouter,
    service: HostedRunService,
    control_plane: ControlPlaneService,
) -> None:
    @router.get("/v1/systems", response_model=SystemListResponse)
    async def list_systems(http_request: Request) -> SystemListResponse:
        ctx = _resolve_tenant_context(service, http_request)
        try:
            return control_plane.list_systems(ctx)
        except ControlPlaneError as exc:
            _raise_http(exc)

    @router.get("/v1/systems/{system_name}", response_model=SystemDeploymentResponse)
    async def get_system(system_name: str, http_request: Request) -> SystemDeploymentResponse:
        ctx = _resolve_tenant_context(service, http_request)
        try:
            return control_plane.get_system(ctx, system_name)
        except ControlPlaneError as exc:
            _raise_http(exc)

    @router.get("/v1/systems/{system_name}/revisions", response_model=list[SystemRevisionSummary])
    async def list_revisions(
        system_name: str,
        http_request: Request,
    ) -> list[SystemRevisionSummary]:
        ctx = _resolve_tenant_context(service, http_request)
        try:
            return control_plane.list_revisions(ctx, system_name)
        except ControlPlaneError as exc:
            _raise_http(exc)


def _register_system_write_routes(
    router: APIRouter,
    service: HostedRunService,
    control_plane: ControlPlaneService,
) -> None:
    @router.post("/v1/systems", response_model=SystemDeploymentResponse, status_code=201)
    async def deploy_system(
        request: SystemDeployRequest,
        http_request: Request,
    ) -> SystemDeploymentResponse:
        ctx = _resolve_tenant_context(service, http_request)
        try:
            return control_plane.deploy_system(ctx, request)
        except ControlPlaneError as exc:
            _raise_http(exc)

    @router.post("/v1/systems/{system_name}/promote", response_model=SystemDeploymentResponse)
    async def promote_system(
        system_name: str,
        http_request: Request,
        request: SystemPromoteRequest | None = None,
    ) -> SystemDeploymentResponse:
        ctx = _resolve_tenant_context(service, http_request)
        notes = request.notes if request is not None else ""
        try:
            return control_plane.promote_system(ctx, system_name, notes=notes)
        except ControlPlaneError as exc:
            _raise_http(exc)

    @router.post("/v1/systems/{system_name}/rollback", response_model=SystemDeploymentResponse)
    async def rollback_system(
        system_name: str,
        http_request: Request,
        request: SystemRollbackRequest | None = None,
    ) -> SystemDeploymentResponse:
        ctx = _resolve_tenant_context(service, http_request)
        target = request.target_revision if request is not None else None
        notes = request.notes if request is not None else ""
        try:
            return control_plane.rollback_system(
                ctx, system_name, target_revision=target, notes=notes
            )
        except ControlPlaneError as exc:
            _raise_http(exc)


def _register_run_routes(
    router: APIRouter,
    service: HostedRunService,
    control_plane: ControlPlaneService,
) -> None:
    @router.post(
        "/v1/systems/{system_name}/dispatch",
        response_model=SystemExecutionResponse,
        status_code=202,
    )
    async def dispatch_system(
        system_name: str,
        request: SystemDispatchRequest,
        http_request: Request,
    ) -> SystemExecutionResponse:
        ctx = _resolve_tenant_context(service, http_request)
        header_key = http_request.headers.get("idempotency-key")
        try:
            return await control_plane.dispatch_execution(
                ctx,
                system_name,
                request,
                idempotency_key=header_key,
            )
        except ControlPlaneError as exc:
            _raise_http(exc)

    @router.get("/v1/system-runs/{execution_id}", response_model=SystemExecutionResponse)
    async def get_system_execution(
        execution_id: str,
        http_request: Request,
    ) -> SystemExecutionResponse:
        ctx = _resolve_tenant_context(service, http_request)
        try:
            return control_plane.get_execution(ctx, execution_id)
        except ControlPlaneError as exc:
            _raise_http(exc)

    @router.post("/v1/system-runs/{execution_id}/cancel", response_model=SystemExecutionResponse)
    async def cancel_system_execution(
        execution_id: str,
        http_request: Request,
    ) -> SystemExecutionResponse:
        ctx = _resolve_tenant_context(service, http_request)
        try:
            return control_plane.cancel_execution(ctx, execution_id)
        except ControlPlaneError as exc:
            _raise_http(exc)


def _register_governance_routes(
    router: APIRouter,
    service: HostedRunService,
    control_plane: ControlPlaneService,
) -> None:
    @router.get("/v1/control-plane/events", response_model=ControlPlaneEventsResponse)
    async def list_control_plane_events(
        http_request: Request,
        limit: int = 50,
    ) -> ControlPlaneEventsResponse:
        ctx = _resolve_tenant_context(service, http_request)
        try:
            return control_plane.list_events(ctx, limit=limit)
        except ControlPlaneError as exc:
            _raise_http(exc)

    @router.get("/v1/control-plane/usage", response_model=TenantQuotaUsageResponse)
    async def get_control_plane_usage(http_request: Request) -> TenantQuotaUsageResponse:
        ctx = _resolve_tenant_context(service, http_request)
        try:
            return control_plane.get_quota_usage(ctx)
        except ControlPlaneError as exc:
            _raise_http(exc)


def build_control_plane_router(
    service: HostedRunService,
    control_plane: ControlPlaneService,
) -> APIRouter:
    """Create the versioned ``/v1/systems`` and ``/v1/system-runs`` API router."""
    router = APIRouter()
    _register_system_read_routes(router, service, control_plane)
    _register_system_write_routes(router, service, control_plane)
    _register_run_routes(router, service, control_plane)
    _register_governance_routes(router, service, control_plane)
    return router


__all__ = ["build_control_plane_router"]
