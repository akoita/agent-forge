"""SQLite-backed durable control-plane store for multi-agent deployments and runs.

Persists immutable system revisions, stable/canary deployment pointers, atomic
rollback metadata, tenant-isolated system executions with idempotency keys and
fencing-token leases, and tenant-scoped governance events.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from agent_forge_cloud.service.store import (
    TERMINAL_RUN_STATUSES,
    IdempotencyConflictError,
    _format_dt,
    _parse_dt,
)

if TYPE_CHECKING:
    from collections.abc import Iterator


@dataclass(frozen=True)
class SystemRevisionRecord:
    """Immutable registered revision of a multi-agent system manifest."""

    revision_id: str
    tenant_id: str
    system_name: str
    revision_number: int
    spec_digest: str
    spec_yaml: str
    spec_json: str
    status: str
    created_by: str
    created_at: datetime
    notes: str


@dataclass(frozen=True)
class SystemDeploymentRecord:
    """Mutable traffic-routing pointers for a tenant's deployed system."""

    tenant_id: str
    system_name: str
    stable_revision_id: str
    canary_revision_id: str | None
    canary_weight: int
    previous_stable_revision_id: str | None
    updated_by: str
    updated_at: datetime


@dataclass(frozen=True)
class ExecutionLease:
    """Active worker execution lease and fencing token for a system dispatch."""

    execution_id: str
    lease_token: str
    lease_owner: str
    attempt: int
    expires_at: datetime


@dataclass(frozen=True)
class SystemExecutionRecord:
    """Snapshot of a persisted control-plane system execution."""

    execution_id: str
    tenant_id: str
    system_name: str
    revision_id: str
    revision_number: int
    track: str
    goal: str
    idempotency_key: str | None
    request_fingerprint: str
    workspace_dir: Path
    status: str
    dispatch_state: str
    attempt: int
    lease_owner: str | None
    lease_token: str | None
    lease_expires_at: datetime | None
    estimated_tokens: int
    estimated_cost_usd: float
    dry_run: bool
    result_json: str | None
    error_json: str | None
    created_by: str
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    used_tokens: int | None = None
    """Tokens the run really used, once it reported them; quotas count the estimate until then."""
    used_cost_usd: float | None = None
    """What the run really cost, once it reported it."""


@dataclass(frozen=True)
class ControlPlaneEventRecord:
    """Immutable tenant-scoped governance event persisted in SQLite."""

    event_id: str
    tenant_id: str
    action: str
    resource_type: str
    resource_id: str
    actor: str
    outcome: str
    detail_json: str
    created_at: datetime


@dataclass(frozen=True)
class TenantUsageSnapshot:
    """Aggregated resource and spend metrics used for tenant quota checks."""

    systems_count: int
    active_executions: int
    daily_tokens: int
    daily_spend_usd: float


def _row_to_revision(row: sqlite3.Row) -> SystemRevisionRecord:
    return SystemRevisionRecord(
        revision_id=str(row["revision_id"]),
        tenant_id=str(row["tenant_id"]),
        system_name=str(row["system_name"]),
        revision_number=int(row["revision_number"]),
        spec_digest=str(row["spec_digest"]),
        spec_yaml=str(row["spec_yaml"]),
        spec_json=str(row["spec_json"]),
        status=str(row["status"]),
        created_by=str(row["created_by"]),
        created_at=_parse_dt(row["created_at"]) or datetime.now(UTC),
        notes=str(row["notes"]),
    )


def _row_to_deployment(row: sqlite3.Row) -> SystemDeploymentRecord:
    return SystemDeploymentRecord(
        tenant_id=str(row["tenant_id"]),
        system_name=str(row["system_name"]),
        stable_revision_id=str(row["stable_revision_id"]),
        canary_revision_id=row["canary_revision_id"],
        canary_weight=int(row["canary_weight"]),
        previous_stable_revision_id=row["previous_stable_revision_id"],
        updated_by=str(row["updated_by"]),
        updated_at=_parse_dt(row["updated_at"]) or datetime.now(UTC),
    )


def _row_to_execution(row: sqlite3.Row) -> SystemExecutionRecord:
    return SystemExecutionRecord(
        execution_id=str(row["execution_id"]),
        tenant_id=str(row["tenant_id"]),
        system_name=str(row["system_name"]),
        revision_id=str(row["revision_id"]),
        revision_number=int(row["revision_number"]),
        track=str(row["track"]),
        goal=str(row["goal"]),
        idempotency_key=row["idempotency_key"],
        request_fingerprint=str(row["request_fingerprint"]),
        workspace_dir=Path(str(row["workspace_dir"])),
        status=str(row["status"]),
        dispatch_state=str(row["dispatch_state"]),
        attempt=int(row["attempt"]),
        lease_owner=row["lease_owner"],
        lease_token=row["lease_token"],
        lease_expires_at=_parse_dt(row["lease_expires_at"]),
        estimated_tokens=int(row["estimated_tokens"]),
        estimated_cost_usd=float(row["estimated_cost_usd"]),
        dry_run=bool(row["dry_run"]),
        result_json=row["result_json"],
        error_json=row["error_json"],
        created_by=str(row["created_by"]),
        created_at=_parse_dt(row["created_at"]) or datetime.now(UTC),
        started_at=_parse_dt(row["started_at"]),
        completed_at=_parse_dt(row["completed_at"]),
        used_tokens=int(row["used_tokens"]) if row["used_tokens"] is not None else None,
        used_cost_usd=(float(row["used_cost_usd"]) if row["used_cost_usd"] is not None else None),
    )


def _row_to_event(row: sqlite3.Row) -> ControlPlaneEventRecord:
    return ControlPlaneEventRecord(
        event_id=str(row["event_id"]),
        tenant_id=str(row["tenant_id"]),
        action=str(row["action"]),
        resource_type=str(row["resource_type"]),
        resource_id=str(row["resource_id"]),
        actor=str(row["actor"]),
        outcome=str(row["outcome"]),
        detail_json=str(row["detail_json"]),
        created_at=_parse_dt(row["created_at"]) or datetime.now(UTC),
    )


class ControlPlaneStore:
    """SQLite persistence layer for versioned system deploys and durable runs."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    @property
    def db_path(self) -> Path:
        """Return the SQLite database path."""
        return self._db_path

    def initialize(self) -> None:
        """Create schema tables and indexes if absent."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            self._create_tables(conn)
        finally:
            conn.close()

    def _create_tables(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS system_revisions (
                revision_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                system_name TEXT NOT NULL,
                revision_number INTEGER NOT NULL,
                spec_digest TEXT NOT NULL,
                spec_yaml TEXT NOT NULL,
                spec_json TEXT NOT NULL,
                status TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_system_revisions_num
            ON system_revisions (tenant_id, system_name, revision_number)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS system_deployments (
                tenant_id TEXT NOT NULL,
                system_name TEXT NOT NULL,
                stable_revision_id TEXT NOT NULL,
                canary_revision_id TEXT,
                canary_weight INTEGER NOT NULL DEFAULT 0,
                previous_stable_revision_id TEXT,
                updated_by TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (tenant_id, system_name)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS system_executions (
                execution_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                system_name TEXT NOT NULL,
                revision_id TEXT NOT NULL,
                revision_number INTEGER NOT NULL,
                track TEXT NOT NULL,
                goal TEXT NOT NULL,
                idempotency_key TEXT,
                request_fingerprint TEXT NOT NULL,
                workspace_dir TEXT NOT NULL,
                status TEXT NOT NULL,
                dispatch_state TEXT NOT NULL,
                attempt INTEGER NOT NULL DEFAULT 0,
                lease_owner TEXT,
                lease_token TEXT,
                lease_expires_at TEXT,
                estimated_tokens INTEGER NOT NULL DEFAULT 0,
                estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
                dry_run INTEGER NOT NULL DEFAULT 1,
                result_json TEXT,
                error_json TEXT,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                used_tokens INTEGER,
                used_cost_usd REAL
            )
            """
        )
        # Databases created before real executions (#299) lack the usage columns.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(system_executions)")}
        for column, sql_type in (("used_tokens", "INTEGER"), ("used_cost_usd", "REAL")):
            if column not in columns:
                conn.execute(f"ALTER TABLE system_executions ADD COLUMN {column} {sql_type}")
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_system_executions_idem
            ON system_executions (tenant_id, idempotency_key)
            WHERE idempotency_key IS NOT NULL
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_system_executions_tenant_status
            ON system_executions (tenant_id, status, created_at)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS control_plane_events (
                event_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                action TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                actor TEXT NOT NULL,
                outcome TEXT NOT NULL,
                detail_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_cp_events_tenant_created
            ON control_plane_events (tenant_id, created_at)
            """
        )

    def deploy_revision(
        self,
        *,
        tenant_id: str,
        system_name: str,
        spec_digest: str,
        spec_yaml: str,
        spec_json: str,
        strategy: Literal["replace", "canary"],
        canary_weight: int,
        actor: str,
        notes: str = "",
        now: datetime | None = None,
    ) -> tuple[SystemRevisionRecord, SystemDeploymentRecord]:
        """Register a new immutable system revision and update deployment routing."""
        ts = _format_dt(now or datetime.now(UTC))
        rev_id = f"rev-{uuid.uuid4().hex[:12]}"
        with self._transaction() as conn:
            dep_row = conn.execute(
                "SELECT * FROM system_deployments WHERE tenant_id = ? AND system_name = ?",
                (tenant_id, system_name),
            ).fetchone()
            if strategy == "canary":
                if dep_row is None:
                    msg = (
                        f"Cannot deploy canary for '{system_name}' "
                        "without an existing stable revision."
                    )
                    raise ValueError(msg)
                if not 1 <= canary_weight <= 99:
                    msg = "Canary deployment weight must be between 1 and 99."
                    raise ValueError(msg)

            max_row = conn.execute(
                """
                SELECT COALESCE(MAX(revision_number), 0) AS max_rev
                FROM system_revisions
                WHERE tenant_id = ? AND system_name = ?
                """,
                (tenant_id, system_name),
            ).fetchone()
            rev_num = int(max_row["max_rev"]) + 1 if max_row is not None else 1
            rev_status = "canary" if strategy == "canary" else "active"
            conn.execute(
                """
                INSERT INTO system_revisions (
                    revision_id, tenant_id, system_name, revision_number,
                    spec_digest, spec_yaml, spec_json, status, created_by, created_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rev_id,
                    tenant_id,
                    system_name,
                    rev_num,
                    spec_digest,
                    spec_yaml,
                    spec_json,
                    rev_status,
                    actor,
                    ts,
                    notes,
                ),
            )
            self._upsert_deployment_for_deploy(
                conn,
                dep_row=dep_row,
                tenant_id=tenant_id,
                system_name=system_name,
                rev_id=rev_id,
                strategy=strategy,
                canary_weight=canary_weight,
                actor=actor,
                ts=ts,
            )
            rev_row = conn.execute(
                "SELECT * FROM system_revisions WHERE revision_id = ?", (rev_id,)
            ).fetchone()
            out_dep = conn.execute(
                "SELECT * FROM system_deployments WHERE tenant_id = ? AND system_name = ?",
                (tenant_id, system_name),
            ).fetchone()
            return _row_to_revision(rev_row), _row_to_deployment(out_dep)

    def _upsert_deployment_for_deploy(
        self,
        conn: sqlite3.Connection,
        *,
        dep_row: sqlite3.Row | None,
        tenant_id: str,
        system_name: str,
        rev_id: str,
        strategy: Literal["replace", "canary"],
        canary_weight: int,
        actor: str,
        ts: str,
    ) -> None:
        if dep_row is None:
            conn.execute(
                """
                INSERT INTO system_deployments (
                    tenant_id, system_name, stable_revision_id, canary_revision_id,
                    canary_weight, previous_stable_revision_id, updated_by, updated_at
                ) VALUES (?, ?, ?, NULL, 0, NULL, ?, ?)
                """,
                (tenant_id, system_name, rev_id, actor, ts),
            )
            return

        if strategy == "canary":
            prev_canary = dep_row["canary_revision_id"]
            if prev_canary:
                conn.execute(
                    "UPDATE system_revisions SET status = 'superseded' WHERE revision_id = ?",
                    (prev_canary,),
                )
            conn.execute(
                """
                UPDATE system_deployments
                SET canary_revision_id = ?, canary_weight = ?, updated_by = ?, updated_at = ?
                WHERE tenant_id = ? AND system_name = ?
                """,
                (rev_id, canary_weight, actor, ts, tenant_id, system_name),
            )
            return

        old_stable = str(dep_row["stable_revision_id"])
        conn.execute(
            "UPDATE system_revisions SET status = 'superseded' WHERE revision_id = ?",
            (old_stable,),
        )
        old_canary = dep_row["canary_revision_id"]
        if old_canary:
            conn.execute(
                "UPDATE system_revisions SET status = 'superseded' WHERE revision_id = ?",
                (old_canary,),
            )
        conn.execute(
            """
            UPDATE system_deployments
            SET stable_revision_id = ?, canary_revision_id = NULL, canary_weight = 0,
                previous_stable_revision_id = ?, updated_by = ?, updated_at = ?
            WHERE tenant_id = ? AND system_name = ?
            """,
            (rev_id, old_stable, actor, ts, tenant_id, system_name),
        )

    def promote_canary(
        self,
        *,
        tenant_id: str,
        system_name: str,
        actor: str,
        now: datetime | None = None,
    ) -> SystemDeploymentRecord:
        """Promote the active canary revision to become the stable revision."""
        ts = _format_dt(now or datetime.now(UTC))
        with self._transaction() as conn:
            dep_row = conn.execute(
                "SELECT * FROM system_deployments WHERE tenant_id = ? AND system_name = ?",
                (tenant_id, system_name),
            ).fetchone()
            if dep_row is None:
                raise LookupError(f"System '{system_name}' not found for tenant '{tenant_id}'")
            canary_id = dep_row["canary_revision_id"]
            if not canary_id:
                raise ValueError(
                    f"System '{system_name}' has no active canary revision to promote."
                )
            old_stable = str(dep_row["stable_revision_id"])
            conn.execute(
                "UPDATE system_revisions SET status = 'superseded' WHERE revision_id = ?",
                (old_stable,),
            )
            conn.execute(
                "UPDATE system_revisions SET status = 'active' WHERE revision_id = ?",
                (canary_id,),
            )
            conn.execute(
                """
                UPDATE system_deployments
                SET stable_revision_id = ?, canary_revision_id = NULL, canary_weight = 0,
                    previous_stable_revision_id = ?, updated_by = ?, updated_at = ?
                WHERE tenant_id = ? AND system_name = ?
                """,
                (canary_id, old_stable, actor, ts, tenant_id, system_name),
            )
            out = conn.execute(
                "SELECT * FROM system_deployments WHERE tenant_id = ? AND system_name = ?",
                (tenant_id, system_name),
            ).fetchone()
            return _row_to_deployment(out)

    def rollback_deployment(
        self,
        *,
        tenant_id: str,
        system_name: str,
        target_revision_number: int | None,
        actor: str,
        now: datetime | None = None,
    ) -> SystemDeploymentRecord:
        """Roll back stable routing to a previous or explicitly named revision."""
        ts = _format_dt(now or datetime.now(UTC))
        with self._transaction() as conn:
            dep_row = conn.execute(
                "SELECT * FROM system_deployments WHERE tenant_id = ? AND system_name = ?",
                (tenant_id, system_name),
            ).fetchone()
            if dep_row is None:
                raise LookupError(f"System '{system_name}' not found for tenant '{tenant_id}'")

            target_rev = self._resolve_rollback_target(
                conn,
                dep_row=dep_row,
                tenant_id=tenant_id,
                system_name=system_name,
                target_revision_number=target_revision_number,
            )
            current_stable = str(dep_row["stable_revision_id"])
            if current_stable != target_rev.revision_id:
                conn.execute(
                    "UPDATE system_revisions SET status = 'rolled_back' WHERE revision_id = ?",
                    (current_stable,),
                )
            old_canary = dep_row["canary_revision_id"]
            if old_canary and str(old_canary) != target_rev.revision_id:
                conn.execute(
                    "UPDATE system_revisions SET status = 'rolled_back' WHERE revision_id = ?",
                    (old_canary,),
                )
            conn.execute(
                "UPDATE system_revisions SET status = 'active' WHERE revision_id = ?",
                (target_rev.revision_id,),
            )
            prev_ptr = current_stable if current_stable != target_rev.revision_id else None
            conn.execute(
                """
                UPDATE system_deployments
                SET stable_revision_id = ?, canary_revision_id = NULL, canary_weight = 0,
                    previous_stable_revision_id = ?, updated_by = ?, updated_at = ?
                WHERE tenant_id = ? AND system_name = ?
                """,
                (target_rev.revision_id, prev_ptr, actor, ts, tenant_id, system_name),
            )
            out = conn.execute(
                "SELECT * FROM system_deployments WHERE tenant_id = ? AND system_name = ?",
                (tenant_id, system_name),
            ).fetchone()
            return _row_to_deployment(out)

    def _resolve_rollback_target(
        self,
        conn: sqlite3.Connection,
        *,
        dep_row: sqlite3.Row,
        tenant_id: str,
        system_name: str,
        target_revision_number: int | None,
    ) -> SystemRevisionRecord:
        if target_revision_number is not None:
            row = conn.execute(
                """
                SELECT * FROM system_revisions
                WHERE tenant_id = ? AND system_name = ? AND revision_number = ?
                """,
                (tenant_id, system_name, target_revision_number),
            ).fetchone()
            if row is None:
                raise LookupError(
                    f"Revision {target_revision_number} not found for '{system_name}'"
                )
            return _row_to_revision(row)
        prev_id = dep_row["previous_stable_revision_id"]
        if not prev_id:
            raise ValueError(
                f"System '{system_name}' has no previous stable revision to roll back to."
            )
        row = conn.execute(
            "SELECT * FROM system_revisions WHERE revision_id = ?",
            (prev_id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"Previous revision '{prev_id}' missing for '{system_name}'")
        return _row_to_revision(row)

    def get_deployment(self, tenant_id: str, system_name: str) -> SystemDeploymentRecord | None:
        """Return deployment state for ``(tenant_id, system_name)`` if present."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM system_deployments WHERE tenant_id = ? AND system_name = ?",
                (tenant_id, system_name),
            ).fetchone()
            return _row_to_deployment(row) if row is not None else None
        finally:
            conn.close()

    def list_deployments(self, tenant_id: str) -> list[SystemDeploymentRecord]:
        """List all deployed systems belonging exclusively to *tenant_id*."""
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM system_deployments
                WHERE tenant_id = ?
                ORDER BY system_name ASC
                """,
                (tenant_id,),
            ).fetchall()
            return [_row_to_deployment(r) for r in rows]
        finally:
            conn.close()

    def count_tenant_systems(self, tenant_id: str) -> int:
        """Return number of distinct systems deployed under *tenant_id*."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM system_deployments WHERE tenant_id = ?",
                (tenant_id,),
            ).fetchone()
            return int(row["cnt"]) if row is not None else 0
        finally:
            conn.close()

    def get_revision(
        self,
        revision_id: str,
        *,
        tenant_id: str | None = None,
    ) -> SystemRevisionRecord | None:
        """Fetch an immutable revision by ID, optionally scoped to *tenant_id*."""
        conn = self._connect()
        try:
            if tenant_id is not None:
                row = conn.execute(
                    "SELECT * FROM system_revisions WHERE revision_id = ? AND tenant_id = ?",
                    (revision_id, tenant_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM system_revisions WHERE revision_id = ?",
                    (revision_id,),
                ).fetchone()
            return _row_to_revision(row) if row is not None else None
        finally:
            conn.close()

    def list_revisions(self, tenant_id: str, system_name: str) -> list[SystemRevisionRecord]:
        """List immutable revisions for ``(tenant_id, system_name)`` ordered newest first."""
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM system_revisions
                WHERE tenant_id = ? AND system_name = ?
                ORDER BY revision_number DESC
                """,
                (tenant_id, system_name),
            ).fetchall()
            return [_row_to_revision(r) for r in rows]
        finally:
            conn.close()

    def create_or_get_execution(
        self,
        *,
        execution_id: str,
        tenant_id: str,
        system_name: str,
        revision_id: str,
        revision_number: int,
        track: str,
        goal: str,
        idempotency_key: str | None,
        request_fingerprint: str,
        workspace_dir: Path,
        estimated_tokens: int,
        estimated_cost_usd: float,
        dry_run: bool,
        created_by: str,
        created_at: datetime | None = None,
    ) -> tuple[SystemExecutionRecord, bool]:
        """Atomically persist a new execution or replay an existing idempotent one."""
        created_str = _format_dt(created_at or datetime.now(UTC))
        with self._transaction() as conn:
            if idempotency_key is not None:
                existing = conn.execute(
                    """
                    SELECT * FROM system_executions
                    WHERE tenant_id = ? AND idempotency_key = ?
                    """,
                    (tenant_id, idempotency_key),
                ).fetchone()
                if existing is not None:
                    record = _row_to_execution(existing)
                    if record.request_fingerprint != request_fingerprint:
                        msg = "idempotency key already used with a different dispatch payload"
                        raise IdempotencyConflictError(msg)
                    return record, False

            conn.execute(
                """
                INSERT INTO system_executions (
                    execution_id, tenant_id, system_name, revision_id, revision_number,
                    track, goal, idempotency_key, request_fingerprint, workspace_dir,
                    status, dispatch_state, attempt, estimated_tokens, estimated_cost_usd,
                    dry_run, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'accepted', 'pending', 0, ?, ?, ?, ?, ?)
                """,
                (
                    execution_id,
                    tenant_id,
                    system_name,
                    revision_id,
                    revision_number,
                    track,
                    goal,
                    idempotency_key,
                    request_fingerprint,
                    str(workspace_dir),
                    estimated_tokens,
                    estimated_cost_usd,
                    1 if dry_run else 0,
                    created_by,
                    created_str,
                ),
            )
            inserted = conn.execute(
                "SELECT * FROM system_executions WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
            return _row_to_execution(inserted), True

    def mark_dispatched(self, execution_id: str) -> None:
        """Mark an accepted execution as queued for worker execution."""
        with self._transaction() as conn:
            conn.execute(
                """
                UPDATE system_executions
                SET status = CASE WHEN status = 'accepted' THEN 'queued' ELSE status END,
                    dispatch_state = 'dispatched'
                WHERE execution_id = ? AND status NOT IN ('completed', 'failed', 'cancelled')
                """,
                (execution_id,),
            )

    def try_claim_lease(
        self,
        execution_id: str,
        *,
        worker_id: str,
        lease_ttl_seconds: float,
        now: datetime | None = None,
    ) -> ExecutionLease | None:
        """Atomically claim ownership of a non-terminal system execution."""
        current = (now or datetime.now(UTC)).astimezone(UTC)
        current_str = _format_dt(current)
        expires_at = current + timedelta(seconds=lease_ttl_seconds)
        expires_str = _format_dt(expires_at)

        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM system_executions WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
            if row is None or str(row["status"]) in TERMINAL_RUN_STATUSES:
                return None
            existing_expiry = row["lease_expires_at"]
            if (
                str(row["status"]) == "running"
                and existing_expiry is not None
                and existing_expiry > current_str
            ):
                return None

            attempt = int(row["attempt"]) + 1
            token = uuid.uuid4().hex
            conn.execute(
                """
                UPDATE system_executions
                SET status = 'running',
                    dispatch_state = 'dispatched',
                    attempt = ?,
                    lease_owner = ?,
                    lease_token = ?,
                    lease_expires_at = ?,
                    started_at = COALESCE(started_at, ?)
                WHERE execution_id = ?
                """,
                (attempt, worker_id, token, expires_str, current_str, execution_id),
            )
            return ExecutionLease(
                execution_id=execution_id,
                lease_token=token,
                lease_owner=worker_id,
                attempt=attempt,
                expires_at=expires_at,
            )

    def renew_lease(
        self,
        execution_id: str,
        *,
        lease_token: str,
        lease_ttl_seconds: float,
        now: datetime | None = None,
    ) -> bool:
        """Extend the lease expiration if the caller still owns *lease_token*."""
        current = (now or datetime.now(UTC)).astimezone(UTC)
        expires_str = _format_dt(current + timedelta(seconds=lease_ttl_seconds))
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE system_executions
                SET lease_expires_at = ?
                WHERE execution_id = ? AND status = 'running' AND lease_token = ?
                """,
                (expires_str, execution_id, lease_token),
            )
            return cursor.rowcount == 1

    def finalize_execution(
        self,
        execution_id: str,
        *,
        lease_token: str,
        status: Literal["completed", "failed", "cancelled"],
        completed_at: datetime | None = None,
        result_json: str | None = None,
        error_json: str | None = None,
    ) -> bool:
        """Atomically persist terminal execution state iff *lease_token* still matches."""
        completed_str = _format_dt(completed_at or datetime.now(UTC))
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE system_executions
                SET status = ?,
                    completed_at = ?,
                    result_json = COALESCE(?, result_json),
                    error_json = ?,
                    lease_owner = NULL,
                    lease_token = NULL,
                    lease_expires_at = NULL
                WHERE execution_id = ? AND lease_token = ? AND status = 'running'
                """,
                (status, completed_str, result_json, error_json, execution_id, lease_token),
            )
            return cursor.rowcount == 1

    def record_execution_usage(self, execution_id: str, *, tokens: int, cost_usd: float) -> None:
        """Store what a run really used; tenant quotas then count it instead of the estimate."""
        with self._transaction() as conn:
            conn.execute(
                """
                UPDATE system_executions SET used_tokens = ?, used_cost_usd = ?
                WHERE execution_id = ?
                """,
                (max(0, int(tokens)), max(0.0, float(cost_usd)), execution_id),
            )

    def cancel_execution(
        self,
        execution_id: str,
        *,
        tenant_id: str,
        completed_at: datetime | None = None,
        error_json: str | None = None,
    ) -> tuple[SystemExecutionRecord | None, bool]:
        """Cancel a non-terminal execution belonging to *tenant_id*."""
        completed_str = _format_dt(completed_at or datetime.now(UTC))
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM system_executions WHERE execution_id = ? AND tenant_id = ?",
                (execution_id, tenant_id),
            ).fetchone()
            if row is None:
                return None, False
            existing = _row_to_execution(row)
            if existing.status in TERMINAL_RUN_STATUSES:
                return existing, False
            conn.execute(
                """
                UPDATE system_executions
                SET status = 'cancelled',
                    completed_at = ?,
                    error_json = COALESCE(?, error_json),
                    lease_owner = NULL,
                    lease_token = NULL,
                    lease_expires_at = NULL
                WHERE execution_id = ? AND tenant_id = ?
                  AND status NOT IN ('completed', 'failed', 'cancelled')
                """,
                (completed_str, error_json, execution_id, tenant_id),
            )
            updated = conn.execute(
                "SELECT * FROM system_executions WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
            return (_row_to_execution(updated) if updated is not None else None), True

    def list_recoverable(
        self,
        *,
        now: datetime | None = None,
        reclaim_all_running: bool = False,
    ) -> list[SystemExecutionRecord]:
        """Return system executions needing dispatch or expired-lease recovery."""
        current_str = _format_dt((now or datetime.now(UTC)).astimezone(UTC))
        conn = self._connect()
        try:
            if reclaim_all_running:
                rows = conn.execute(
                    """
                    SELECT * FROM system_executions
                    WHERE status IN ('accepted', 'queued', 'running')
                    ORDER BY created_at ASC
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM system_executions
                    WHERE (status = 'accepted' AND dispatch_state = 'pending')
                       OR status = 'queued'
                       OR (
                           status = 'running'
                           AND (lease_expires_at IS NULL OR lease_expires_at <= ?)
                       )
                    ORDER BY created_at ASC
                    """,
                    (current_str,),
                ).fetchall()
            return [_row_to_execution(r) for r in rows]
        finally:
            conn.close()

    def requeue_for_recovery(self, execution_id: str, *, expected_attempt: int) -> bool:
        """Reset an uncompleted or lease-expired execution for queue re-dispatch."""
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE system_executions
                SET status = 'queued',
                    dispatch_state = 'dispatched',
                    lease_owner = NULL,
                    lease_token = NULL,
                    lease_expires_at = NULL
                WHERE execution_id = ?
                  AND attempt = ?
                  AND status IN ('accepted', 'queued', 'running')
                """,
                (execution_id, expected_attempt),
            )
            return cursor.rowcount == 1

    def get_execution(
        self,
        execution_id: str,
        *,
        tenant_id: str | None = None,
    ) -> SystemExecutionRecord | None:
        """Fetch an execution record, optionally enforced to belong to *tenant_id*."""
        conn = self._connect()
        try:
            if tenant_id is not None:
                row = conn.execute(
                    "SELECT * FROM system_executions WHERE execution_id = ? AND tenant_id = ?",
                    (execution_id, tenant_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM system_executions WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
            return _row_to_execution(row) if row is not None else None
        finally:
            conn.close()

    def list_executions(self, tenant_id: str, *, limit: int = 50) -> list[SystemExecutionRecord]:
        """List recent executions belonging strictly to *tenant_id*."""
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM system_executions
                WHERE tenant_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (tenant_id, max(1, limit)),
            ).fetchall()
            return [_row_to_execution(r) for r in rows]
        finally:
            conn.close()

    def get_tenant_usage(self, tenant_id: str, *, since: datetime) -> TenantUsageSnapshot:
        """Return systems count, active execution count, and daily token/spend totals."""
        since_str = _format_dt(since)
        conn = self._connect()
        try:
            sys_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM system_deployments WHERE tenant_id = ?",
                (tenant_id,),
            ).fetchone()
            exec_row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN status IN ('accepted', 'queued', 'running')
                        THEN 1 ELSE 0 END), 0) AS active_cnt,
                    COALESCE(SUM(CASE WHEN created_at >= ?
                        AND (status != 'cancelled' OR used_tokens IS NOT NULL)
                        THEN COALESCE(used_tokens, estimated_tokens) ELSE 0 END), 0)
                        AS daily_tokens,
                    COALESCE(SUM(CASE WHEN created_at >= ?
                        AND (status != 'cancelled' OR used_cost_usd IS NOT NULL)
                        THEN COALESCE(used_cost_usd, estimated_cost_usd) ELSE 0.0 END), 0.0)
                        AS daily_cost
                FROM system_executions
                WHERE tenant_id = ?
                """,
                (since_str, since_str, tenant_id),
            ).fetchone()
            return TenantUsageSnapshot(
                systems_count=int(sys_row["cnt"]) if sys_row is not None else 0,
                active_executions=int(exec_row["active_cnt"]) if exec_row is not None else 0,
                daily_tokens=int(exec_row["daily_tokens"]) if exec_row is not None else 0,
                daily_spend_usd=float(exec_row["daily_cost"]) if exec_row is not None else 0.0,
            )
        finally:
            conn.close()

    def record_event(
        self,
        *,
        tenant_id: str,
        action: str,
        resource_type: str,
        resource_id: str,
        actor: str,
        outcome: str,
        detail: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> ControlPlaneEventRecord:
        """Append an immutable tenant-scoped governance event."""
        event_id = f"evt-{uuid.uuid4().hex[:12]}"
        ts = _format_dt(now or datetime.now(UTC))
        detail_json = json.dumps(detail or {}, sort_keys=True)
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO control_plane_events (
                    event_id, tenant_id, action, resource_type, resource_id,
                    actor, outcome, detail_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    tenant_id,
                    action,
                    resource_type,
                    resource_id,
                    actor,
                    outcome,
                    detail_json,
                    ts,
                ),
            )
            row = conn.execute(
                "SELECT * FROM control_plane_events WHERE event_id = ?", (event_id,)
            ).fetchone()
            return _row_to_event(row)

    def list_events(self, tenant_id: str, *, limit: int = 50) -> list[ControlPlaneEventRecord]:
        """List recent governance events scoped exclusively to *tenant_id*."""
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM control_plane_events
                WHERE tenant_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (tenant_id, max(1, limit)),
            ).fetchall()
            return [_row_to_event(r) for r in rows]
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


__all__ = [
    "ControlPlaneEventRecord",
    "ControlPlaneStore",
    "ExecutionLease",
    "IdempotencyConflictError",
    "SystemDeploymentRecord",
    "SystemExecutionRecord",
    "SystemRevisionRecord",
    "TenantUsageSnapshot",
]
