"""FastAPI app for the hosted agent-forge service contract."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import shutil
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

try:
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse
except ImportError as exc:
    msg = (
        "Hosted service requires optional dependencies. "
        "Install with: pip install 'agent-forge[service]'"
    )
    raise ImportError(msg) from exc

from agent_forge import __version__
from agent_forge.agent.models import AgentConfig
from agent_forge.agent.receipt import run_receipt
from agent_forge.config import USER_CONFIG_DIR, ForgeConfig, load_config
from agent_forge.observability.cost import build_pricing_overrides
from agent_forge.orchestration.event_stream import (
    JournalEventSink,
    RunEventStream,
    StreamEventPage,
)
from agent_forge.orchestration.events import EventBus
from agent_forge.orchestration.queue import InMemoryQueue, Task, TaskStatus
from agent_forge.orchestration.worker import Worker
from agent_forge.profiles import AgentProfile, load_profiles
from agent_forge_cloud.service.control_plane import ControlPlaneService
from agent_forge_cloud.service.control_plane_router import build_control_plane_router
from agent_forge_cloud.service.conversations import ConversationService
from agent_forge_cloud.service.conversations_router import build_conversations_router
from agent_forge_cloud.service.models import (
    ErrorResponse,
    HealthResponse,
    LogsResponse,
    ReportProvenance,
    ReportTarget,
    RunArtifactRef,
    RunError,
    RunReceipt,
    RunReport,
    RunRequest,
    RunStatus,
    TargetRef,
)
from agent_forge_cloud.service.secrets_broker import HostSecretBroker
from agent_forge_cloud.service.security import ServiceClientPolicy, load_client_registry
from agent_forge_cloud.service.store import (
    TERMINAL_RUN_STATUSES,
    HostedRunStore,
    IdempotencyConflictError,
    PersistedRun,
)
from agent_forge_cloud.service.system_executor import SystemRunExecutor

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from agent_forge.agent.budget import CancellationToken
    from agent_forge.orchestration.event_stream import StreamEvent
    from agent_forge.sandbox.base import Sandbox
from agent_forge_cloud.service.access import RunAccessMixin
from agent_forge_cloud.service.execution import RunExecutionMixin
from agent_forge_cloud.service.run_record import (  # noqa: F401
    _REPORT_RELATIVE_PATH,
    _REPORT_REQUIRED_FIELDS,
    HostedRunRecord,
)
from agent_forge_cloud.service.runs_router import build_runs_router, request_origin
from agent_forge_cloud.service.sources import RunSourceMixin

_logger = logging.getLogger(__name__)


def _for_shared_host(config: ForgeConfig) -> ForgeConfig:
    """*config* with one user's share of a host that runs work for many.

    The defaults that suit someone's own computer, half of its CPUs and long
    checks, would let one run slow the others. A value the operator set stays.
    """
    config = config.model_copy(deep=True)
    if config.sandbox.cpu_limit == "auto":
        config.sandbox.cpu_limit = 1.0
    if "check_timeout_seconds" not in config.sandbox.model_fields_set:
        config.sandbox.check_timeout_seconds = config.sandbox.timeout_seconds
    return config


class HostedRunService(RunAccessMixin, RunSourceMixin, RunExecutionMixin):
    """In-process implementation of the versioned hosted run API."""

    def __init__(
        self,
        *,
        service_root: Path | None = None,
        runs_dir: Path | None = None,
        config: ForgeConfig | None = None,
        instance_id: str | None = None,
        persona: str | None = None,
    ) -> None:
        self._config = config or load_config()
        if self._config.sandbox.backend in {"auto", "native"}:
            # Hosted runs execute untrusted repositories for many users: they use
            # Docker, never the local OS sandbox (ADR-005, ADR-039).
            self._config = self._config.model_copy(deep=True)
            self._config.sandbox.backend = "docker"
        self._config = _for_shared_host(self._config)
        base_root = service_root or Path(self._config.service.root_dir).expanduser()
        self._instance_id = instance_id
        self._persona_id = persona
        # Isolate workspace per instance when instance_id is set
        self._service_root = base_root / instance_id if instance_id else base_root
        self._runs_dir = Path(runs_dir) if runs_dir is not None else (USER_CONFIG_DIR / "runs")
        self._queue = InMemoryQueue()
        self._event_bus = EventBus()
        self._event_sink = JournalEventSink(base_dir=self._runs_dir)
        self._store = HostedRunStore(self._service_root / "runs.db")
        self._store_initialized = False
        self._worker_id = f"{instance_id or 'service'}-{uuid.uuid4().hex[:8]}"
        self._records: dict[str, HostedRunRecord] = {}
        self._cancel_tokens: dict[str, CancellationToken] = {}
        self._active_sandboxes: dict[str, Sandbox] = {}
        self._client_policies: dict[str, ServiceClientPolicy] = {}
        self._profile_registry: dict[str, AgentProfile] = {}
        self._resolved_persona: AgentProfile | None = None
        self._access_log_path = self._service_root / "audit" / "events.jsonl"  # boundary-ok
        self._worker = Worker(
            queue=self._queue,
            event_bus=self._event_bus,
            task_runner=self._make_task_runner(),
            poll_interval=0.05,
        )
        self._recovery_task: asyncio.Task[None] | None = None
        self._conversations = ConversationService(self)

    async def start(self) -> None:
        """Start persistence hydration, dispatch recovery, and the background worker."""
        self._service_root.mkdir(parents=True, exist_ok=True)
        self._ensure_store_initialized()
        self._hydrate_records_from_store()
        clients_path = Path(self._config.service.clients_path).expanduser()
        self._client_policies = load_client_registry(clients_path)
        # Load core + plugin profiles (auto-discover from the checkout's plugins/ directory)
        import agent_forge

        checkout_root = Path(agent_forge.__file__).resolve().parents[1]
        plugin_profile_dirs = list((checkout_root / "plugins").glob("*/profiles"))
        self._profile_registry = load_profiles(plugin_profile_dirs if plugin_profile_dirs else None)
        # Validate and resolve persona if set
        if self._persona_id is not None:
            if self._persona_id not in self._profile_registry:
                available = ", ".join(sorted(self._profile_registry)) or "(none)"
                msg = (
                    f"unknown persona profile: '{self._persona_id}'. "
                    f"Available profiles: {available}"
                )
                raise ValueError(msg)
            self._resolved_persona = self._profile_registry[self._persona_id]
        await self._event_sink.attach(self._event_bus)
        self._conversations.load()
        await self.recover_runs(reclaim_all_running=True)
        await self._worker.start()
        self._recovery_task = asyncio.create_task(self._recovery_loop())

    async def stop(self) -> None:
        """Stop background recovery and worker loops cleanly."""
        if self._recovery_task is not None:
            self._recovery_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._recovery_task
            self._recovery_task = None
        await self._conversations.stop()
        try:
            await self._worker.stop()
        finally:
            await self._event_sink.detach(self._event_bus)

    async def create_run(
        self,
        request: RunRequest,
        *,
        headers: dict[str, str] | None = None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> RunStatus:
        """Accept a new hosted run request, persist it durably, and enqueue dispatch."""
        self._ensure_store_initialized()
        client_service_id, client_policy = self._authenticate_headers(
            headers,
            request_origin=request_origin,
            user_agent=user_agent,
        )
        self._authorize_submission(
            request=request,
            client_service_id=client_service_id,
            client_policy=client_policy,
            request_origin=request_origin,
            user_agent=user_agent,
        )
        self._validate_request(request)
        if client_service_id is not None and request.client.service_id is None:
            # Echo the authenticated client rather than the omitted field.
            request = request.model_copy(
                update={
                    "client": request.client.model_copy(update={"service_id": client_service_id})
                }
            )

        owner_service_id = client_service_id or request.client.service_id
        owner_key = owner_service_id or request.client.name
        idempotency_key = self._resolve_idempotency_key(request, headers)
        request_fingerprint = self._request_fingerprint(request)
        if idempotency_key is not None:
            existing = self._store.get_by_idempotency_key(owner_key, idempotency_key)
            if existing is not None:
                if existing.request_fingerprint != request_fingerprint:
                    self._raise_idempotency_conflict()
                existing_record = self._hydrate_record(existing)
                return await self._status_for_record(existing_record)

        self._enforce_quotas(
            client_service_id,
            request=request,
            request_origin=request_origin,
            user_agent=user_agent,
        )
        run_id = f"run_{uuid.uuid4().hex[:16]}"
        workspace_dir = self._materialize_source(run_id, request)
        prompt = self._build_task_prompt(request)
        agent_config = AgentConfig(
            model=self._config.agent.default_model,
            max_iterations=request.profile.max_iterations or self._config.agent.max_iterations,
            max_tokens_per_run=self._config.agent.max_tokens_per_run,
            temperature=self._config.agent.temperature,
        )
        created_at = datetime.now(UTC)
        try:
            persisted, created = self._store.create_or_get(
                run_id=run_id,
                owner_service_id=owner_service_id,
                owner_key=owner_key,
                idempotency_key=idempotency_key,
                request_fingerprint=request_fingerprint,
                request_json=request.model_dump_json(),
                workspace_dir=workspace_dir,
                task_prompt=prompt,
                agent_config_json=self._serialize_agent_config(agent_config),
                request_origin=request_origin,
                user_agent=user_agent,
                created_at=created_at,
            )
        except IdempotencyConflictError:
            shutil.rmtree(workspace_dir, ignore_errors=True)
            self._raise_idempotency_conflict()

        if not created:
            shutil.rmtree(workspace_dir, ignore_errors=True)
            existing_record = self._hydrate_record(persisted)
            return await self._status_for_record(existing_record)

        record = self._hydrate_record(persisted)
        self._append_access_event(
            event="run.accepted",
            client_service_id=owner_service_id,
            run_id=run_id,
            request_id=request.client.request_id,
            profile_id=request.profile.id,
            submitted_at=record.created_at,
            final_status="accepted",
            request_origin=request_origin,
            user_agent=user_agent,
        )
        task = Task(
            id=run_id,
            task_description=prompt,
            repo_path=str(workspace_dir),
            config=agent_config,
        )
        await self._dispatch_new_task(record, task)
        return self._build_status(record, status="accepted")

    async def get_status(
        self,
        run_id: str,
        *,
        headers: dict[str, str] | None = None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> RunStatus:
        """Return the current lifecycle document for a run."""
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
        return await self._status_for_record(record)

    async def cancel_run(
        self,
        run_id: str,
        *,
        headers: dict[str, str] | None = None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> RunStatus:
        """Cancel a queued or active run, stop its sandbox, and clean up workspace."""
        client_service_id, _ = self._authenticate_headers(
            headers,
            request_origin=request_origin,
            user_agent=user_agent,
        )
        self._ensure_store_initialized()
        record = self._require_record(run_id)
        self._authorize_run_access(
            record,
            client_service_id=client_service_id,
            request_origin=request_origin,
            user_agent=user_agent,
        )

        token = self._cancel_tokens.get(run_id)
        if token is not None:
            token.cancel("Cancelled by operator")

        now = datetime.now(UTC)
        persisted, transitioned = self._store.cancel_run(run_id, completed_at=now)
        if persisted is not None:
            record = self._hydrate_record(persisted)
        elif record.status not in TERMINAL_RUN_STATUSES:
            record.status = "cancelled"
            record.completed_at = now
            transitioned = True

        with contextlib.suppress(KeyError):
            await self._queue.cancel(run_id)

        active_sandbox = self._active_sandboxes.pop(run_id, None)
        if active_sandbox is not None:
            with contextlib.suppress(Exception):
                await active_sandbox.stop()

        self._cleanup_ephemeral_workspace(record.workspace_dir)

        if transitioned:
            self._append_access_event(
                event="run.cancelled",
                client_service_id=record.owner_service_id or record.request.client.service_id,
                run_id=record.run_id,
                request_id=record.request.client.request_id,
                profile_id=record.request.profile.id,
                submitted_at=record.created_at,
                final_status="cancelled",
                reason="cancelled via API",
                request_origin=request_origin,
                user_agent=user_agent,
            )

        return await self._status_for_record(record)

    def _cleanup_ephemeral_workspace(self, workspace_dir: Path) -> None:
        """Remove staged workspace only when strictly inside service sources root."""
        sources_root = (self._service_root / "sources").resolve()
        try:
            resolved = workspace_dir.resolve()
        except OSError:
            return
        if not resolved.is_relative_to(sources_root) or resolved == sources_root:
            return
        shutil.rmtree(resolved, ignore_errors=True)
        # Also remove the run container directory under sources/<run_id> if empty/owned
        parent = resolved.parent
        if parent != sources_root and parent.is_relative_to(sources_root):
            shutil.rmtree(parent, ignore_errors=True)

    def get_report(
        self,
        run_id: str,
        *,
        headers: dict[str, str] | None = None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> RunReport:
        """Return the machine report for a completed run."""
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
        if record.status == "cancelled":
            raise RuntimeError("run_cancelled")
        if record.error is not None or record.status == "failed":
            raise RuntimeError("run_failed")
        if record.report_json is not None:
            payload = json.loads(record.report_json)
        elif record.report_path.exists():
            payload = json.loads(record.report_path.read_text(encoding="utf-8"))
        else:
            raise RuntimeError("run_not_completed")
        if "schema_version" not in payload:
            payload["schema_version"] = record.request.effective_report_schema
        if "run_id" not in payload:
            payload["run_id"] = run_id
        if "target" not in payload:
            payload["target"] = self._report_target(request=record.request).model_dump()
        if "provenance" not in payload:
            payload["provenance"] = ReportProvenance(
                profile_id=record.request.profile.id,
                source_digest=record.request.source.source_digest,
            ).model_dump()
        return RunReport.model_validate(payload)

    def get_receipt(
        self,
        run_id: str,
        *,
        headers: dict[str, str] | None = None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> RunReceipt:
        """Return what a finished run changed, ran, verified and cost.

        Raises:
            KeyError: The run is unknown.
            RuntimeError: It has not ended, or ended before the agent started.
        """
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
        if record.status not in TERMINAL_RUN_STATUSES:
            raise RuntimeError("run_not_completed")
        receipt = run_receipt(
            run_id,
            pricing_overrides=build_pricing_overrides(self._config),
            workspace_root=str(record.workspace_dir),
            base_dir=self._runs_dir,
        )
        if receipt is None:
            raise RuntimeError("run_never_started")
        return RunReceipt(run_id=run_id, **receipt)

    def get_logs(
        self,
        run_id: str,
        *,
        headers: dict[str, str] | None = None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> LogsResponse:
        """Return the persisted artifact references for a run."""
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
        artifacts = {
            "run_dir": str(record.run_dir),
            "run_json": str(record.run_dir / "run.json"),
            "messages_jsonl": str(record.run_dir / "messages.jsonl"),
            "events_jsonl": str(record.run_dir / "events.jsonl"),
            "stream_jsonl": str(self._runs_dir / run_id / "stream.jsonl"),
            "summary_json": str(record.run_dir / "summary.json"),
            "report_json": str(record.report_path),
        }
        return LogsResponse(run_id=run_id, logs_url=None, inline=None, artifacts=artifacts)

    def get_events(
        self,
        run_id: str,
        *,
        after_seq: int = -1,
        limit: int = 100,
        headers: dict[str, str] | None = None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> StreamEventPage:
        """Return a paginated slice of typed lifecycle events for a run."""
        self._authorize_stream_access(
            run_id,
            headers=headers,
            request_origin=request_origin,
            user_agent=user_agent,
        )
        return RunEventStream(run_id, base_dir=self._runs_dir).read_page(
            after_seq=after_seq,
            limit=limit,
        )

    def stream_events(
        self,
        run_id: str,
        *,
        after_seq: int = -1,
        page_size: int = 100,
        poll_interval: float = 0.05,
        headers: dict[str, str] | None = None,
        request_origin: str | None = None,
        user_agent: str | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Authorize access synchronously and return a live event iterator."""
        self._authorize_stream_access(
            run_id,
            headers=headers,
            request_origin=request_origin,
            user_agent=user_agent,
        )
        return RunEventStream(run_id, base_dir=self._runs_dir).follow(
            after_seq=after_seq,
            page_size=page_size,
            poll_interval=poll_interval,
        )

    def _require_record(self, run_id: str) -> HostedRunRecord:
        record = self._sync_record_from_store(run_id)
        if record is None:
            raise KeyError(run_id)
        return record

    def _is_run_cancelled(self, run_id: str) -> bool:
        persisted = self._store.get(run_id)
        return persisted is not None and persisted.status == "cancelled"

    def _ensure_store_initialized(self) -> None:
        if not self._store_initialized:
            self._store.initialize()
            self._store_initialized = True

    def _hydrate_record(self, persisted: PersistedRun) -> HostedRunRecord:
        existing = self._records.get(persisted.run_id)
        request = RunRequest.model_validate_json(persisted.request_json)
        error = RunError.model_validate_json(persisted.error_json) if persisted.error_json else None
        if existing is None:
            record = HostedRunRecord(
                run_id=persisted.run_id,
                request=request,
                workspace_dir=persisted.workspace_dir,
                created_at=persisted.created_at,
                owner_service_id=persisted.owner_service_id,
                idempotency_key=persisted.idempotency_key,
                status=persisted.status,
                request_origin=persisted.request_origin,
                user_agent=persisted.user_agent,
                started_at=persisted.started_at,
                completed_at=persisted.completed_at,
                error=error,
                report_json=persisted.report_json,
            )
            self._records[persisted.run_id] = record
            return record

        existing.workspace_dir = persisted.workspace_dir
        existing.owner_service_id = persisted.owner_service_id
        existing.idempotency_key = persisted.idempotency_key
        existing.status = persisted.status
        existing.started_at = persisted.started_at or existing.started_at
        existing.completed_at = persisted.completed_at or existing.completed_at
        if error is not None:
            existing.error = error
        if persisted.report_json is not None:
            existing.report_json = persisted.report_json
        return existing

    def _hydrate_records_from_store(self) -> None:
        for persisted in self._store.list_all():
            self._hydrate_record(persisted)

    def _sync_record_from_store(self, run_id: str) -> HostedRunRecord | None:
        if self._store_initialized:
            persisted = self._store.get(run_id)
            if persisted is not None:
                return self._hydrate_record(persisted)
        return self._records.get(run_id)

    def _serialize_agent_config(self, config: AgentConfig) -> str:
        return json.dumps(asdict(config))

    def _deserialize_agent_config(self, raw: str) -> AgentConfig:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            msg = "persisted agent_config must be a JSON object"
            raise ValueError(msg)
        return AgentConfig(**payload)

    def _ensure_record_persisted(self, record: HostedRunRecord, task: Task) -> None:
        if self._store.get(record.run_id) is not None:
            return
        agent_config = (
            task.config
            if isinstance(task.config, AgentConfig)
            else AgentConfig(model=str(task.config.model))
        )
        owner_service_id = record.owner_service_id or record.request.client.service_id
        owner_key = owner_service_id or record.request.client.name
        self._store.create_or_get(
            run_id=record.run_id,
            owner_service_id=owner_service_id,
            owner_key=owner_key,
            idempotency_key=record.idempotency_key,
            request_fingerprint=self._request_fingerprint(record.request),
            request_json=record.request.model_dump_json(),
            workspace_dir=record.workspace_dir,
            task_prompt=task.task_description,
            agent_config_json=self._serialize_agent_config(agent_config),
            request_origin=record.request_origin,
            user_agent=record.user_agent,
            created_at=record.created_at,
        )

    def _resolve_idempotency_key(
        self,
        request: RunRequest,
        headers: dict[str, str] | None,
    ) -> str | None:
        header_key: str | None = None
        if headers:
            lowered = {k.lower(): v for k, v in headers.items()}
            raw_header = lowered.get("idempotency-key")
            if raw_header is not None:
                header_key = raw_header.strip()
                if not header_key:
                    self._deny(
                        status_code=400,
                        code="invalid_request",
                        message="Idempotency-Key header must not be empty",
                        request_origin=None,
                        user_agent=None,
                    )
        body_key = request.idempotency_key.strip() if request.idempotency_key is not None else None
        if body_key is not None and not body_key:
            self._deny(
                status_code=400,
                code="invalid_request",
                message="idempotency_key must not be empty",
                request_origin=None,
                user_agent=None,
            )
        if header_key is not None and body_key is not None and header_key != body_key:
            self._deny(
                status_code=400,
                code="invalid_request",
                message="conflicting Idempotency-Key header and request.idempotency_key",
                request_origin=None,
                user_agent=None,
            )
        return header_key or body_key

    def _request_fingerprint(self, request: RunRequest) -> str:
        payload = request.model_dump(mode="json", exclude={"idempotency_key"})
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _raise_idempotency_conflict(self) -> NoReturn:
        raise HTTPException(
            status_code=409,
            detail=ErrorResponse(
                error=RunError(
                    code="invalid_request",
                    message="idempotency key already used with a different request payload",
                    retryable=False,
                )
            ).model_dump(),
        )

    async def _dispatch_new_task(self, record: HostedRunRecord, task: Task) -> None:
        try:
            await self._queue.enqueue(task)
        except Exception as exc:  # noqa: BLE001 — preserve accepted record for recovery loop
            self._append_access_event(
                event="run.dispatch_failed",
                client_service_id=record.owner_service_id or record.request.client.service_id,
                run_id=record.run_id,
                request_id=record.request.client.request_id,
                profile_id=record.request.profile.id,
                submitted_at=record.created_at,
                final_status="accepted",
                reason=str(exc),
                request_origin=record.request_origin,
                user_agent=record.user_agent,
            )
            return
        self._store.mark_dispatched(record.run_id)
        record.status = "queued"

    async def _status_for_record(self, record: HostedRunRecord) -> RunStatus:
        if record.status in TERMINAL_RUN_STATUSES or record.status == "running":
            return self._build_status(record, status=record.status)
        try:
            queue_status = await self._queue.get_status(record.run_id)
            mapped = self._map_status(queue_status)
        except KeyError:
            mapped = record.status
        return self._build_status(record, status=mapped)

    async def recover_runs(
        self,
        *,
        now: datetime | None = None,
        reclaim_all_running: bool = False,
    ) -> list[str]:
        """Recover pending dispatches and expired leases into the worker queue."""
        self._ensure_store_initialized()
        check_time = now.astimezone(UTC) if now is not None else datetime.now(UTC)
        recoverable = self._store.list_recoverable(
            now=check_time,
            reclaim_all_running=reclaim_all_running,
        )
        recovered: list[str] = []
        for persisted in recoverable:
            is_expired_running = persisted.status == "running" and (
                reclaim_all_running
                or persisted.lease_expires_at is None
                or persisted.lease_expires_at <= check_time
            )
            if not is_expired_running and await self._is_queued_or_processing(persisted.run_id):
                continue

            if not self._store.requeue_for_recovery(
                persisted.run_id,
                expected_attempt=persisted.attempt,
            ):
                continue

            record = self._hydrate_record(persisted)
            record.status = "queued"
            if not record.workspace_dir.exists():
                record.workspace_dir = self._materialize_source(record.run_id, record.request)
            agent_config = self._deserialize_agent_config(persisted.agent_config_json)
            task = Task(
                id=record.run_id,
                task_description=persisted.task_prompt,
                repo_path=str(record.workspace_dir),
                config=agent_config,
            )
            try:
                await self._queue.enqueue(task)
            except Exception as exc:  # noqa: BLE001 — keep persisted run recoverable
                _logger.warning("Failed to recover run %s: %s", record.run_id, exc)
                continue
            recovered.append(record.run_id)
        return recovered

    async def _is_queued_or_processing(self, run_id: str) -> bool:
        try:
            queue_status = await self._queue.get_status(run_id)
        except KeyError:
            return False
        return queue_status in (TaskStatus.QUEUED, TaskStatus.PROCESSING)

    async def _recovery_loop(self) -> None:
        interval = self._config.service.recovery_interval_seconds
        while True:
            await asyncio.sleep(interval)
            with contextlib.suppress(Exception):
                await self.recover_runs()
                self._uploads.remove_expired()

    def _build_status(self, record: HostedRunRecord, *, status: str) -> RunStatus:
        return RunStatus(
            run_id=record.run_id,
            status=status,  # type: ignore[arg-type]
            created_at=record.created_at.isoformat(),
            started_at=record.started_at.isoformat() if record.started_at else None,
            completed_at=record.completed_at.isoformat() if record.completed_at else None,
            client=record.request.client,
            profile=record.request.profile,
            status_url=f"/v1/runs/{record.run_id}",
            artifacts=self._artifact_refs(record),
            error=record.error,
        )

    def _artifact_refs(self, record: HostedRunRecord) -> list[RunArtifactRef]:
        include_logs = record.request.artifacts is None or bool(
            record.request.artifacts.include_logs
        )
        artifacts = [
            RunArtifactRef(
                kind="report",
                url=f"/v1/runs/{record.run_id}/report",
                available=record.completed_at is not None and record.error is None,
                content_type="application/json",
            ),
            RunArtifactRef(
                kind="run_metadata",
                url=f"/v1/runs/{record.run_id}/metadata",
                available=True,
                content_type="application/json",
            ),
        ]
        if include_logs:
            artifacts.append(
                RunArtifactRef(
                    kind="logs",
                    url=f"/v1/runs/{record.run_id}/logs",
                    available=record.completed_at is not None,
                    content_type="application/json",
                )
            )
        return artifacts

    def _map_status(self, queue_status: TaskStatus) -> str:
        mapping = {
            TaskStatus.QUEUED: "queued",
            TaskStatus.PROCESSING: "running",
            TaskStatus.COMPLETED: "completed",
            TaskStatus.FAILED: "failed",
        }
        return mapping[queue_status]

    def _report_target(self, *, request: RunRequest) -> ReportTarget:
        target = request.target or TargetRef()
        return ReportTarget(
            kind=target.kind,
            entry=request.source.entry,
            attributes=dict(target.attributes),
        )


def create_app(
    *,
    service_root: Path | None = None,
    runs_dir: Path | None = None,
    config: ForgeConfig | None = None,
    instance_id: str | None = None,
    persona: str | None = None,
) -> FastAPI:
    """Create the hosted service ASGI app."""
    resolved_config = config or load_config()
    service = HostedRunService(
        service_root=service_root,
        runs_dir=runs_dir,
        config=resolved_config,
        instance_id=instance_id,
        persona=persona,
    )
    # Real agents run dispatched systems; a dispatch with dry_run still simulates (#299).
    secret_broker = HostSecretBroker()
    control_plane = ControlPlaneService(
        service_root=service._service_root,
        secret_broker=secret_broker,
        executor_fn=SystemRunExecutor(broker=secret_broker, config=resolved_config),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> Any:
        await service.start()
        await control_plane.start()
        try:
            yield
        finally:
            await control_plane.stop()
            await service.stop()

    app = FastAPI(title="agent-forge hosted service", version=__version__, lifespan=lifespan)
    app.state.service = service
    app.state.control_plane = control_plane

    protected_prefixes = (
        "/v1/runs",
        "/v1/sources",
        "/v1/conversations",
        "/v1/systems",
        "/v1/system-runs",
        "/v1/control-plane",
    )

    @app.middleware("http")
    async def require_hosted_auth(http_request: Request, call_next: Any) -> Any:
        if not resolved_config.service.auth_enabled:
            return await call_next(http_request)
        if not http_request.url.path.startswith(protected_prefixes):
            return await call_next(http_request)

        try:
            service._authenticate_headers(
                dict(http_request.headers),
                request_origin=request_origin(http_request),
                user_agent=http_request.headers.get("user-agent"),
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

        return await call_next(http_request)

    @app.get(resolved_config.service.healthcheck_path, response_model=HealthResponse)
    async def healthcheck() -> HealthResponse:
        resolved_profile = service._resolved_persona
        return HealthResponse(
            status="ok",
            service_root=str(service._service_root),
            queue_backend=resolved_config.queue.backend,
            sandbox_image=resolved_config.sandbox.image,
            instance_id=service._instance_id,
            persona=service._persona_id,
            capabilities=(resolved_profile.capabilities if resolved_profile else []),
            llm_provider=(
                resolved_profile.llm_provider
                if resolved_profile and resolved_profile.llm_provider
                else resolved_config.agent.default_provider
            ),
        )

    app.include_router(build_runs_router(service))
    app.include_router(build_conversations_router(service._conversations))
    app.include_router(build_control_plane_router(service, control_plane))
    return app
