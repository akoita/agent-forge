"""The policy file's shape."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PolicyError(ValueError):
    """A policy file cannot be read or does not match the format."""


class ChangeBudget(BaseModel):
    """Limits on the size of one run's change. ``None`` means no limit."""

    model_config = ConfigDict(extra="forbid")

    max_files: int | None = Field(default=None, ge=1)
    """Files the patch may add, edit, delete or rename."""
    max_added_lines: int | None = Field(default=None, ge=0)
    max_deleted_lines: int | None = Field(default=None, ge=0)
    max_changed_lines: int | None = Field(default=None, ge=1)
    """Added plus deleted lines."""

    def stricter(self, other: ChangeBudget) -> ChangeBudget:
        """Return the tighter of the two limits for every rule."""
        merged: dict[str, int | None] = {}
        for name in type(self).model_fields:
            mine, theirs = getattr(self, name), getattr(other, name)
            values = [v for v in (mine, theirs) if v is not None]
            merged[name] = min(values) if values else None
        return ChangeBudget(**merged)

    @property
    def empty(self) -> bool:
        """Whether no rule is set."""
        return all(getattr(self, name) is None for name in type(self).model_fields)


class ChangePolicy(BaseModel):
    """One policy file (``version = 1``)."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    protected_paths: list[str] = Field(default_factory=list)
    """Added to ``verify.protected_paths``: a run that changes them ends ``check_tampered``."""
    budget: ChangeBudget = Field(default_factory=ChangeBudget)
    lanes: dict[str, Any] | None = None
    """Risk lanes and their rules for Super-Agent tickets, read from the project's file only."""
    sources: list[str] = Field(default_factory=list, exclude=True)
    """The files this policy was read from, for messages."""

    @field_validator("lanes")
    @classmethod
    def _valid_lanes(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            from agent_forge.orchestration.lanes import LanePolicy

            LanePolicy.from_policy_section(value)  # raises a ValueError naming the problem
        return value

    @field_validator("version")
    @classmethod
    def _known_version(cls, value: int) -> int:
        if value != 1:
            msg = f"Unknown policy version {value}; this agent-forge reads version 1."
            raise ValueError(msg)
        return value

    @field_validator("protected_paths")
    @classmethod
    def _normalize(cls, value: list[str]) -> list[str]:
        from agent_forge.agent.check_integrity import normalize_protected_paths

        return normalize_protected_paths(value)

    def merge(self, other: ChangePolicy) -> ChangePolicy:
        """Combine two policies: protected paths add up, the stricter budget wins.

        Lanes are not combined: they come from the project's file alone.
        """
        paths = list(dict.fromkeys([*self.protected_paths, *other.protected_paths]))
        return ChangePolicy(
            protected_paths=paths,
            budget=self.budget.stricter(other.budget),
            lanes=other.lanes if other.lanes is not None else self.lanes,
            sources=[*self.sources, *other.sources],
        )
