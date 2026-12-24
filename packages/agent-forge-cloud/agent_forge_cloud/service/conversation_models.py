"""Request and response models of hosted conversations (`/v1/conversations`)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_forge_cloud.service.models import (
    ClientRef,
    ProfileRef,
    RunError,
    SourceRef,
)

ConversationAccessLevel = Literal["review", "boundary"]
"""The access levels at which a person answers; ``auto`` and ``full`` answer by rule."""

TurnStatus = Literal[
    "running", "waiting_for_approval", "completed", "failed", "cancelled", "interrupted"
]


class ConversationRequest(BaseModel):
    """Start a conversation about one source."""

    model_config = ConfigDict(extra="forbid")

    client: ClientRef
    profile: ProfileRef
    source: SourceRef
    access_level: ConversationAccessLevel = "boundary"


class TurnRequest(BaseModel):
    """One message to the agent."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=20_000)


class ApprovalAnswer(BaseModel):
    """A person's answer to one pending action."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["allow", "deny"]
    digest: str = Field(min_length=64, max_length=64)
    """The pending action's ``digest``, so an answer covers only what was shown."""


class PendingApproval(BaseModel):
    """An action that waits for a person, with everything it would do."""

    approval_id: str
    turn: int
    tool: str
    arguments: dict[str, Any]
    category: str
    reason: str
    rule: str
    digest: str
    requested_at: str
    expires_at: str


class ConversationTurn(BaseModel):
    """One message and what came of it."""

    turn: int
    run_id: str
    status: TurnStatus
    message: str
    reply: str = ""
    error: RunError | None = None
    started_at: str
    completed_at: str | None = None
    cost_usd: float = 0.0


class Conversation(BaseModel):
    """A conversation's state."""

    schema_version: Literal["agent-forge-conversation-v1"] = "agent-forge-conversation-v1"
    conversation_id: str
    access_level: ConversationAccessLevel
    profile: ProfileRef
    created_at: str
    turns: list[ConversationTurn] = Field(default_factory=list)
    pending_approvals: list[PendingApproval] = Field(default_factory=list)
    cost_usd: float = 0.0


class ConversationDiff(BaseModel):
    """What the conversation changed in its folder since the start."""

    conversation_id: str
    patch: str
