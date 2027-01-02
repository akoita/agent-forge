"""Pydantic models for the hosted agent-forge service contract."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

TASK_RESULT_SCHEMA = "agent-forge-task-result-v1"
"""Schema of the result document a hosted coding-task run writes as its report."""

RunLifecycleStatus = Literal["accepted", "queued", "running", "completed", "failed", "cancelled"]
SourceKind = Literal["archive_uri", "repository_uri", "git_repository", "local_path", "upload"]
TargetAttribute = str | int | float | bool
ConfidenceLevel = Literal["low", "medium", "high"]
DeliveryMode = Literal["pull", "callback"]
ArtifactKind = Literal["report", "logs", "run_metadata"]
ErrorCode = Literal[
    "invalid_request",
    "unsupported_profile",
    "unsupported_source_kind",
    "source_fetch_failed",
    "sandbox_start_failed",
    "sandbox_execution_failed",
    "report_generation_failed",
    "report_invalid_json",
    "report_schema_invalid",
    "policy_denied",
    "unauthorized",
    "quota_exceeded",
]


class ClientRef(BaseModel):
    """Identifies the external caller that submitted the run."""

    model_config = ConfigDict(extra="forbid")

    name: str
    request_id: str
    service_id: str | None = None


class ProfileRef(BaseModel):
    """Describes the policy or template to apply for a run."""

    model_config = ConfigDict(extra="forbid")

    id: str
    report_schema: str | None = None
    max_iterations: int | None = Field(default=None, ge=1)


class TaskRef(BaseModel):
    """A coding task the run must complete and prove with a check command."""

    model_config = ConfigDict(extra="forbid")

    instruction: str = Field(min_length=1, max_length=20_000)
    verify_command: str = Field(min_length=1, max_length=2_000)


class UploadedSource(BaseModel):
    """Where an uploaded source waits for the run that uses it."""

    uri: str
    """Send it as ``source.uri`` with ``source.kind`` set to ``upload``."""
    size_bytes: int
    sha256: str
    expires_in_seconds: int


class SourceRef(BaseModel):
    """Reference to the source material the service should work on."""

    model_config = ConfigDict(extra="forbid")

    kind: SourceKind
    uri: str
    archive_format: Literal["zip", "tar.gz"] | None = None
    entry: str | None = None
    """File, module or symbol the run should start from."""
    source_digest: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_entry(cls, data: Any) -> Any:
        # v1 clients sent the entry point as a domain-named field.
        if isinstance(data, dict) and "entry_contract" in data:
            data = dict(data)
            legacy = data.pop("entry_contract")
            data.setdefault("entry", legacy)
        return data


_LEGACY_TARGET_FIELDS = ("network", "chain_id", "contract_address")
_MAX_TARGET_ATTRIBUTES = 20
_MAX_ATTRIBUTE_KEY = 64
_MAX_ATTRIBUTE_VALUE = 500


class TargetRef(BaseModel):
    """Optional description of what the run targets, for extensions to interpret.

    The core reads only ``kind`` and passes ``attributes`` through untouched:
    a profile's extension gives them meaning.
    """

    model_config = ConfigDict(extra="forbid")

    kind: str | None = Field(default=None, max_length=100)
    attributes: dict[str, TargetAttribute] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_fields(cls, data: Any) -> Any:
        # v1 clients sent deployment details as top-level fields; keep them working.
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if "submission_kind" in data:
            data.setdefault("kind", data.pop("submission_kind"))
        attributes = dict(data.get("attributes") or {})
        for key in _LEGACY_TARGET_FIELDS:
            if key in data:
                value = data.pop(key)
                if value is not None:
                    attributes.setdefault(key, value)
        if attributes:
            data["attributes"] = attributes
        return data

    @model_validator(mode="after")
    def _bound_attributes(self) -> TargetRef:
        if len(self.attributes) > _MAX_TARGET_ATTRIBUTES:
            msg = f"target.attributes holds at most {_MAX_TARGET_ATTRIBUTES} entries"
            raise ValueError(msg)
        for key, value in self.attributes.items():
            if not key or len(key) > _MAX_ATTRIBUTE_KEY or len(str(value)) > _MAX_ATTRIBUTE_VALUE:
                msg = (
                    f"target.attributes keys are 1-{_MAX_ATTRIBUTE_KEY} characters and "
                    f"values at most {_MAX_ATTRIBUTE_VALUE}"
                )
                raise ValueError(msg)
        return self


class ArtifactPolicy(BaseModel):
    """Controls how result artifacts should be delivered."""

    model_config = ConfigDict(extra="forbid")

    result_delivery: DeliveryMode | None = None
    include_logs: bool | None = None


class RunRequest(BaseModel):
    """Versioned submission payload for hosted runs."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["agent-forge-run-request-v1"]
    client: ClientRef
    profile: ProfileRef
    source: SourceRef
    task: TaskRef | None = None
    target: TargetRef | None = None
    artifacts: ArtifactPolicy | None = None
    idempotency_key: str | None = None

    @model_validator(mode="after")
    def _require_task_or_report_schema(self) -> RunRequest:
        if self.task is None and not self.profile.report_schema:
            msg = "profile.report_schema is required unless the request sets task"
            raise ValueError(msg)
        return self

    @property
    def effective_report_schema(self) -> str:
        """Return the schema of the run's result document."""
        if self.task is not None:
            return TASK_RESULT_SCHEMA
        return self.profile.report_schema or ""


class RunArtifactRef(BaseModel):
    """Reference to a machine-consumable artifact emitted by the run."""

    model_config = ConfigDict(extra="forbid")

    kind: ArtifactKind
    url: str
    available: bool
    content_type: str


class RunError(BaseModel):
    """Structured error payload for rejected or failed runs."""

    model_config = ConfigDict(extra="forbid")

    code: ErrorCode
    message: str
    retryable: bool


class RunStatus(BaseModel):
    """Versioned status document returned by the service."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["agent-forge-run-v1"] = "agent-forge-run-v1"
    run_id: str
    status: RunLifecycleStatus
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None
    client: ClientRef | None = None
    profile: ProfileRef | None = None
    status_url: str | None = None
    artifacts: list[RunArtifactRef] = Field(default_factory=list)
    error: RunError | None = None


class ErrorResponse(BaseModel):
    """Envelope returned for machine-readable failures."""

    model_config = ConfigDict(extra="forbid")

    error: RunError


class ReportTarget(BaseModel):
    """The request's target and entry point, added to a report that names none."""

    model_config = ConfigDict(extra="forbid")

    kind: str | None = None
    entry: str | None = None
    attributes: dict[str, TargetAttribute] = Field(default_factory=dict)


class ReportProvenance(BaseModel):
    """Captures which profile and source digest produced the report."""

    model_config = ConfigDict(extra="forbid")

    profile_id: str | None = None
    source_digest: str | None = None


class RunReport(BaseModel):
    """Generic envelope for machine-readable reports produced by hosted runs."""

    model_config = ConfigDict(extra="allow")

    schema_version: str
    run_id: str
    summary: str
    confidence: ConfidenceLevel | None = None
    benchmark_id: str | None = None
    target: dict[str, Any] | None = None
    """The target the report covers; extensions define its fields."""
    provenance: ReportProvenance | None = None


class ReceiptFile(BaseModel):
    """One file the run changed, with its line counts."""

    path: str
    added: int
    removed: int
    edits: int


class ReceiptCommand(BaseModel):
    """One shell command the run executed."""

    command: str
    exit_code: int
    duration_ms: int


class ReceiptVerification(BaseModel):
    """The independent check, run on a clean checkout with the patch applied."""

    command: str
    passed: bool
    exit_code: int | None = None
    reason: str = ""


class RunReceipt(BaseModel):
    """What a finished run changed, ran, verified and cost, taken from its journal."""

    schema_version: Literal["agent-forge-run-receipt-v1"] = "agent-forge-run-receipt-v1"
    run_id: str
    files: list[ReceiptFile]
    commands: list[ReceiptCommand]
    verification: ReceiptVerification | None = None
    tokens: dict[str, int]
    cost_usd: float
    duration_seconds: float
    tool_calls: int
    state: str
    problems: list[dict[str, str]]
    model_fallback: dict[str, str] | None = None


class LogsResponse(BaseModel):
    """References the persisted artifacts for a completed run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    inline: str | None = None
    logs_url: str | None = None
    artifacts: dict[str, str]


class HealthResponse(BaseModel):
    """Readiness information for a hosted deployment."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]
    service_root: str
    queue_backend: str
    sandbox_image: str
    # Multi-instance persona metadata
    instance_id: str | None = None
    persona: str | None = None
    capabilities: list[str] = []
    llm_provider: str | None = None
