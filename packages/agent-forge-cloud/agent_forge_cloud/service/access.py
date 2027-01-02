"""Authentication, authorization, quotas and the access log for hosted runs."""

from __future__ import annotations

import hmac
import json
import logging
import os
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NoReturn, cast

from fastapi import HTTPException

from agent_forge_cloud.service.models import (
    ErrorResponse,
    RunError,
    RunRequest,
)
from agent_forge_cloud.service.sources import names_server_path
from agent_forge_cloud.service.store import (
    TERMINAL_RUN_STATUSES,
)

if TYPE_CHECKING:
    from agent_forge_cloud.service.security import ServiceClientPolicy

from agent_forge_cloud.service.run_record import HostedRunRecord, _HostedRunState

_logger = logging.getLogger("agent_forge_cloud.service.app")


class RunAccessMixin(_HostedRunState):
    """Methods of :class:`HostedRunService`; see that class for state."""

    def _authorize_stream_access(
        self,
        run_id: str,
        *,
        headers: dict[str, str] | None = None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> HostedRunRecord:
        client_service_id, _ = self._authenticate_headers(
            headers,
            request_origin=request_origin,
            user_agent=user_agent,
        )
        record = self._require_record(run_id)
        self._authorize_run_access(
            record,
            client_service_id=client_service_id,
            request_origin=request_origin,
            user_agent=user_agent,
        )
        return record

    def _authenticate_headers(
        self,
        headers: dict[str, str] | None,
        *,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[str | None, ServiceClientPolicy | None]:
        if not self._config.service.auth_enabled:
            return None, None

        header_name = self._config.service.api_key_header
        normalized_headers = {key.lower(): value for key, value in (headers or {}).items()}
        provided_key = normalized_headers.get(header_name.lower())
        if not provided_key:
            self._deny(
                status_code=401,
                code="unauthorized",
                message=f"missing service API key header: {header_name}",
                request_origin=request_origin,
                user_agent=user_agent,
            )

        for client_service_id, policy in self._client_policies.items():
            expected_key = os.environ.get(policy.api_key_env, "")
            if expected_key and hmac.compare_digest(provided_key, expected_key):
                return client_service_id, policy

        self._deny(
            status_code=401,
            code="unauthorized",
            message="invalid service API key",
            request_origin=request_origin,
            user_agent=user_agent,
        )
        raise AssertionError("unreachable")

    def _authorize_submission(
        self,
        *,
        request: RunRequest,
        client_service_id: str | None,
        client_policy: ServiceClientPolicy | None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        if client_service_id is None or client_policy is None:
            return

        # The API key identifies the client; ``service_id`` is optional and,
        # when sent, must agree with it.
        requested_service_id = request.client.service_id
        if requested_service_id is not None and requested_service_id != client_service_id:
            self._append_access_event(
                event="run.denied",
                client_service_id=client_service_id,
                request_id=request.client.request_id,
                profile_id=request.profile.id,
                submitted_at=datetime.now(UTC),
                final_status="rejected",
                reason="client service_id does not match authenticated API key",
                request_origin=request_origin,
                user_agent=user_agent,
            )
            self._deny(
                status_code=403,
                code="unauthorized",
                message=(
                    f"client.service_id {requested_service_id!r} does not match the API key's "
                    f"client {client_service_id!r}; omit it or send {client_service_id!r}"
                ),
                request_origin=request_origin,
                user_agent=user_agent,
            )

        if request.profile.id not in client_policy.allowed_profiles:
            self._append_access_event(
                event="run.denied",
                client_service_id=client_service_id,
                request_id=request.client.request_id,
                profile_id=request.profile.id,
                submitted_at=datetime.now(UTC),
                final_status="rejected",
                reason=f"profile not allowed: {request.profile.id}",
                request_origin=request_origin,
                user_agent=user_agent,
            )
            self._deny(
                status_code=403,
                code="policy_denied",
                message=f"profile not allowed for client: {request.profile.id}",
                request_origin=request_origin,
                user_agent=user_agent,
            )

        if (
            request.task is None
            and request.profile.report_schema not in client_policy.allowed_report_schemas
        ):
            self._append_access_event(
                event="run.denied",
                client_service_id=client_service_id,
                request_id=request.client.request_id,
                profile_id=request.profile.id,
                submitted_at=datetime.now(UTC),
                final_status="rejected",
                reason=f"report schema not allowed: {request.profile.report_schema}",
                request_origin=request_origin,
                user_agent=user_agent,
            )
            self._deny(
                status_code=403,
                code="policy_denied",
                message=(f"report schema not allowed for client: {request.profile.report_schema}"),
                request_origin=request_origin,
                user_agent=user_agent,
            )

        if request.source.kind not in client_policy.allowed_source_kinds:
            self._append_access_event(
                event="run.denied",
                client_service_id=client_service_id,
                request_id=request.client.request_id,
                profile_id=request.profile.id,
                submitted_at=datetime.now(UTC),
                final_status="rejected",
                reason=f"source kind not allowed: {request.source.kind}",
                request_origin=request_origin,
                user_agent=user_agent,
            )
            self._deny(
                status_code=403,
                code="policy_denied",
                message=f"source kind not allowed for client: {request.source.kind}",
                request_origin=request_origin,
                user_agent=user_agent,
            )

        local_path_allowed = (
            self._config.service.allow_local_path_sources and client_policy.allow_local_path
        )
        if names_server_path(request) and not local_path_allowed:
            self._append_access_event(
                event="run.denied",
                client_service_id=client_service_id,
                request_id=request.client.request_id,
                profile_id=request.profile.id,
                submitted_at=datetime.now(UTC),
                final_status="rejected",
                reason="sources on the server's disk disabled by service policy",
                request_origin=request_origin,
                user_agent=user_agent,
            )
            self._deny(
                status_code=403,
                code="policy_denied",
                message=(
                    "local_path sources are disabled for hosted clients"
                    if request.source.kind == "local_path"
                    else "addresses on the server's own disk are disabled for hosted clients"
                ),
                request_origin=request_origin,
                user_agent=user_agent,
            )

        source_size_bytes = self._source_size_bytes(request.source.uri)
        if source_size_bytes > self._config.service.max_source_size_bytes:
            self._append_access_event(
                event="run.denied",
                client_service_id=client_service_id,
                request_id=request.client.request_id,
                profile_id=request.profile.id,
                submitted_at=datetime.now(UTC),
                final_status="rejected",
                reason=f"source exceeds max size: {source_size_bytes}",
                request_origin=request_origin,
                user_agent=user_agent,
            )
            self._deny(
                status_code=403,
                code="policy_denied",
                message="source exceeds configured size limit",
                request_origin=request_origin,
                user_agent=user_agent,
            )

    def _authorize_run_access(
        self,
        record: HostedRunRecord,
        *,
        client_service_id: str | None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        if client_service_id is None:
            return
        owner = record.owner_service_id or record.request.client.service_id
        if owner == client_service_id:
            return
        self._append_access_event(
            event="run.denied",
            client_service_id=client_service_id,
            run_id=record.run_id,
            request_id=record.request.client.request_id,
            profile_id=record.request.profile.id,
            submitted_at=record.created_at,
            final_status="rejected",
            reason="attempted to access another client's run",
            request_origin=request_origin,
            user_agent=user_agent,
        )
        self._deny(
            status_code=403,
            code="policy_denied",
            message="run does not belong to authenticated client",
            request_origin=request_origin,
            user_agent=user_agent,
        )

    def _enforce_quotas(
        self,
        client_service_id: str | None,
        *,
        request: RunRequest,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        if client_service_id is None:
            return
        policy = self._client_policies.get(client_service_id)
        if policy is None:
            self._deny(
                status_code=401,
                code="unauthorized",
                message=f"no client policy configured for: {client_service_id}",
                request_origin=request_origin,
                user_agent=user_agent,
            )

        active_runs, daily_runs = self._owner_usage_counts(client_service_id)

        if active_runs >= policy.max_active_runs:
            self._append_access_event(
                event="run.denied",
                client_service_id=client_service_id,
                request_id=request.client.request_id,
                profile_id=request.profile.id,
                submitted_at=datetime.now(UTC),
                final_status="rejected",
                reason=f"max active runs exceeded: {active_runs}",
                request_origin=request_origin,
                user_agent=user_agent,
            )
            self._deny(
                status_code=429,
                code="quota_exceeded",
                message="client has reached the active run limit",
                request_origin=request_origin,
                user_agent=user_agent,
            )

        if daily_runs >= policy.max_runs_per_day:
            self._append_access_event(
                event="run.denied",
                client_service_id=client_service_id,
                request_id=request.client.request_id,
                profile_id=request.profile.id,
                submitted_at=datetime.now(UTC),
                final_status="rejected",
                reason=f"max daily runs exceeded: {daily_runs}",
                request_origin=request_origin,
                user_agent=user_agent,
            )
            self._deny(
                status_code=429,
                code="quota_exceeded",
                message="client has reached the daily run limit",
                request_origin=request_origin,
                user_agent=user_agent,
            )

    def _owner_usage_counts(self, client_service_id: str) -> tuple[int, int]:
        now = datetime.now(UTC)
        # A turn of a conversation counts as a run.
        active_runs, daily_runs = self._conversations.usage(client_service_id, now)
        seen_ids: set[str] = set()
        for record in self._records.values():
            owner = record.owner_service_id or record.request.client.service_id
            if owner != client_service_id:
                continue
            seen_ids.add(record.run_id)
            is_active = record.completed_at is None and record.status not in TERMINAL_RUN_STATUSES
            active_runs += int(is_active)
            daily_runs += int((now - record.created_at).total_seconds() <= 86_400)
        if not self._store_initialized:
            return active_runs, daily_runs
        for persisted in self._store.list_all():
            if persisted.run_id in seen_ids or persisted.owner_service_id != client_service_id:
                continue
            is_active = (
                persisted.completed_at is None and persisted.status not in TERMINAL_RUN_STATUSES
            )
            active_runs += int(is_active)
            daily_runs += int((now - persisted.created_at).total_seconds() <= 86_400)
        return active_runs, daily_runs

    def _append_access_event(
        self,
        *,
        event: str,
        client_service_id: str | None,
        run_id: str | None = None,
        request_id: str | None = None,
        profile_id: str | None = None,
        submitted_at: datetime | None = None,
        final_status: str | None = None,
        reason: str | None = None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "event": event,
            "client_service_id": client_service_id,
            "run_id": run_id,
            "request_id": request_id,
            "profile_id": profile_id,
            "submitted_at": submitted_at.isoformat() if submitted_at else None,
            "final_status": final_status,
            "reason": reason,
            "request_origin": request_origin,
            "user_agent": user_agent,
        }
        self._access_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._access_log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload) + "\n")

    def _deny(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> NoReturn:
        _ = request_origin, user_agent
        raise HTTPException(
            status_code=status_code,
            detail=ErrorResponse(
                error=RunError(
                    code=cast("Any", code),
                    message=message,
                    retryable=False,
                )
            ).model_dump(),
        )
