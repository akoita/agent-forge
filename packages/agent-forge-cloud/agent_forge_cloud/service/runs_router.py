"""FastAPI router for the hosted run endpoints (`/v1/runs`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from agent_forge.orchestration.event_stream import (
    StreamEventPage,  # noqa: TC001 - FastAPI reads route annotations at runtime
)
from agent_forge_cloud.service.models import (
    ErrorResponse,
    LogsResponse,
    RunError,
    RunReceipt,
    RunReport,
    RunRequest,
    RunStatus,
    UploadedSource,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from agent_forge_cloud.service.app import HostedRunService


def request_origin(http_request: Request) -> str | None:
    forwarded_for = http_request.headers.get("x-forwarded-for")
    if forwarded_for:
        return forwarded_for.split(",", 1)[0].strip() or None
    if http_request.client is not None:
        return http_request.client.host
    return None


def _resolve_after_seq(after_seq: int | None, http_request: Request) -> int:
    if after_seq is not None:
        return after_seq
    last_event_id = http_request.headers.get("last-event-id")
    if last_event_id is None:
        return -1
    try:
        return int(last_event_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"invalid Last-Event-ID header: {last_event_id}",
        ) from exc


def build_runs_router(service: HostedRunService) -> APIRouter:  # noqa: C901
    """Routes that submit, inspect, cancel and stream hosted runs."""
    router = APIRouter()
    _request_origin = request_origin

    @router.post("/v1/sources", response_model=UploadedSource, status_code=201)
    async def upload_source(http_request: Request) -> UploadedSource:
        """Upload a source as a ``tar.gz`` body, for a run or a conversation."""
        return await service.upload_source(
            http_request.stream(),
            headers=dict(http_request.headers),
            request_origin=_request_origin(http_request),
            user_agent=http_request.headers.get("user-agent"),
        )

    @router.post("/v1/runs", response_model=RunStatus, status_code=202)
    async def create_run(request: RunRequest, http_request: Request) -> RunStatus:
        return await service.create_run(
            request,
            headers=dict(http_request.headers),
            request_origin=_request_origin(http_request),
            user_agent=http_request.headers.get("user-agent"),
        )

    @router.get("/v1/runs/{run_id}", response_model=RunStatus)
    async def get_run(run_id: str, http_request: Request) -> RunStatus:
        try:
            return await service.get_status(
                run_id,
                headers=dict(http_request.headers),
                request_origin=_request_origin(http_request),
                user_agent=http_request.headers.get("user-agent"),
            )
        except KeyError as exc:
            error = ErrorResponse(
                error=RunError(
                    code="invalid_request",
                    message=f"unknown run id: {run_id}",
                    retryable=False,
                )
            )
            raise HTTPException(status_code=404, detail=error.model_dump()) from exc

    @router.post("/v1/runs/{run_id}/cancel", response_model=RunStatus)
    async def cancel_run(run_id: str, http_request: Request) -> RunStatus:
        try:
            return await service.cancel_run(
                run_id,
                headers=dict(http_request.headers),
                request_origin=_request_origin(http_request),
                user_agent=http_request.headers.get("user-agent"),
            )
        except KeyError as exc:
            error = ErrorResponse(
                error=RunError(
                    code="invalid_request",
                    message=f"unknown run id: {run_id}",
                    retryable=False,
                )
            )
            raise HTTPException(status_code=404, detail=error.model_dump()) from exc

    @router.get("/v1/runs/{run_id}/report", response_model=RunReport)
    async def get_report(run_id: str, http_request: Request) -> RunReport:
        try:
            return service.get_report(
                run_id,
                headers=dict(http_request.headers),
                request_origin=_request_origin(http_request),
                user_agent=http_request.headers.get("user-agent"),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"unknown run id: {run_id}") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get("/v1/runs/{run_id}/receipt", response_model=RunReceipt)
    async def get_receipt(run_id: str, http_request: Request) -> RunReceipt:
        try:
            return service.get_receipt(
                run_id,
                headers=dict(http_request.headers),
                request_origin=_request_origin(http_request),
                user_agent=http_request.headers.get("user-agent"),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"unknown run id: {run_id}") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/v1/runs/{run_id}/logs", response_model=LogsResponse)
    async def get_logs(run_id: str, http_request: Request) -> LogsResponse:
        try:
            return service.get_logs(
                run_id,
                headers=dict(http_request.headers),
                request_origin=_request_origin(http_request),
                user_agent=http_request.headers.get("user-agent"),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"unknown run id: {run_id}") from exc

    @router.get("/v1/runs/{run_id}/events", response_model=None)
    async def get_events(
        run_id: str,
        http_request: Request,
        after_seq: int | None = None,
        limit: int = 100,
        follow: bool = False,
    ) -> StreamEventPage | StreamingResponse:
        effective_after_seq = _resolve_after_seq(after_seq, http_request)
        wants_sse = follow or "text/event-stream" in http_request.headers.get("accept", "").lower()
        headers = dict(http_request.headers)
        origin = _request_origin(http_request)
        user_agent = http_request.headers.get("user-agent")
        try:
            if not wants_sse:
                return service.get_events(
                    run_id,
                    after_seq=effective_after_seq,
                    limit=limit,
                    headers=headers,
                    request_origin=origin,
                    user_agent=user_agent,
                )
            event_iter = service.stream_events(
                run_id,
                after_seq=effective_after_seq,
                page_size=limit,
                headers=headers,
                request_origin=origin,
                user_agent=user_agent,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"unknown run id: {run_id}") from exc

        async def _sse_chunks() -> AsyncIterator[str]:
            async for event in event_iter:
                yield event.to_sse()

        return StreamingResponse(
            _sse_chunks(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return router
