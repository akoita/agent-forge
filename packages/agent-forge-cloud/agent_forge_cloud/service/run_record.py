"""Hosted run record, report constants and the state base shared by the service modules."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge.config import USER_CONFIG_DIR, ForgeConfig

if TYPE_CHECKING:
    import asyncio
    from datetime import datetime

    from agent_forge.agent.budget import CancellationToken
    from agent_forge.orchestration.event_stream import (
        JournalEventSink,
    )
    from agent_forge.orchestration.events import EventBus
    from agent_forge.orchestration.queue import InMemoryQueue, Task
    from agent_forge.orchestration.worker import Worker
    from agent_forge.profiles import AgentProfile
    from agent_forge.sandbox.base import Sandbox
    from agent_forge_cloud.service.conversations import ConversationService
    from agent_forge_cloud.service.models import (
        RunError,
        RunRequest,
    )
    from agent_forge_cloud.service.security import ServiceClientPolicy
    from agent_forge_cloud.service.store import (
        HostedRunStore,
    )

_REPORT_RELATIVE_PATH = Path(".agent-forge/report.json")

_REPORT_REQUIRED_FIELDS = {"schema_version", "run_id", "summary"}


@dataclass
class HostedRunRecord:
    """Record for a hosted run mirrored from durable persistence."""

    run_id: str
    request: RunRequest
    workspace_dir: Path
    created_at: datetime
    owner_service_id: str | None = None
    idempotency_key: str | None = None
    status: str = "accepted"
    request_origin: str | None = None
    user_agent: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: RunError | None = None
    report_json: str | None = None

    @property
    def report_path(self) -> Path:
        """Return the expected machine report path for the run."""
        return self.workspace_dir / _REPORT_RELATIVE_PATH

    @property
    def run_dir(self) -> Path:
        """Return the persisted agent run directory."""
        return USER_CONFIG_DIR / "runs" / self.run_id


class _HostedRunState:
    """State and shared methods the run-service mixins rely on (see HostedRunService)."""

    _config: ForgeConfig
    _instance_id: str | None
    _persona_id: str | None
    _service_root: Path
    _runs_dir: Path
    _queue: InMemoryQueue
    _event_bus: EventBus
    _event_sink: JournalEventSink
    _store: HostedRunStore
    _store_initialized: bool
    _worker_id: str
    _access_log_path: Path
    _worker: Worker
    _records: dict[str, HostedRunRecord]
    _cancel_tokens: dict[str, CancellationToken]
    _active_sandboxes: dict[str, Sandbox]
    _client_policies: dict[str, ServiceClientPolicy]
    _profile_registry: dict[str, AgentProfile]
    _resolved_persona: AgentProfile | None
    _recovery_task: asyncio.Task[None] | None
    _conversations: ConversationService

    if TYPE_CHECKING:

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
        ) -> None: ...

        def _ensure_record_persisted(self, record: HostedRunRecord, task: Task) -> None: ...

        def _ensure_store_initialized(self) -> None: ...

        def _is_run_cancelled(self, run_id: str) -> bool: ...

        def _require_record(self, run_id: str) -> HostedRunRecord: ...

        def _authenticate_headers(
            self,
            headers: dict[str, str] | None,
            *,
            request_origin: str | None = None,
            user_agent: str | None = None,
        ) -> tuple[str | None, ServiceClientPolicy | None]: ...

        def _source_size_bytes(self, source_uri: str) -> int: ...

        def _sync_record_from_store(self, run_id: str) -> HostedRunRecord | None: ...
