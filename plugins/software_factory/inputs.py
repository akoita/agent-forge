"""Load and validate versioned Software Factory inputs from local JSON."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Annotated, Literal, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]*$")]
Text = Annotated[str, StringConstraints(pattern=r"\S")]
Revision = Annotated[str, StringConstraints(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")]
Fact = str | int | bool | None
References = Annotated[list[Identifier], Field(min_length=1)]


class InputError(ValueError):
    """An input file could not be read or did not match the v0 contract."""


class Record(BaseModel):
    """Reject unknown fields and avoid coercing values from JSON."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class IdentifiedRecord(Record):
    """A record with a stable identifier scoped to its collection."""

    id: Identifier


class Requirement(IdentifiedRecord):
    """A requirement that a decision addresses."""

    description: Text


class Check(IdentifiedRecord):
    """A technical check whose command is approved independently of evidence."""

    command: Text


class Decision(IdentifiedRecord):
    """A decision scoped to declared facts, checks, and its reviewer role."""

    requirement_ids: References
    fact_ids: References
    check_ids: References
    reviewer_role: Identifier


class PriorApproval(IdentifiedRecord):
    """A previously recorded human approval for specific reviewed inputs."""

    decision_id: Identifier
    reviewer_role: Identifier
    reviewed_inputs: dict[Identifier, Fact]


class FactSource(IdentifiedRecord):
    """Where to read one fact: a repository file and a JSON Pointer into it."""

    path: Text
    pointer: str

    @field_validator("path")
    @classmethod
    def validate_path(cls, path: str) -> str:
        """Keep the path relative and inside the repository."""
        parts = path.split("/")
        if path.startswith("/") or "\\" in path or any(p in {"", ".", ".."} for p in parts):
            msg = "path must be a relative POSIX path without '.', '..' or empty parts"
            raise ValueError(msg)
        return path

    @field_validator("pointer")
    @classmethod
    def validate_pointer(cls, pointer: str) -> str:
        """Accept an RFC 6901 JSON Pointer."""
        if pointer and not pointer.startswith("/"):
            msg = "pointer must be empty or start with '/'"
            raise ValueError(msg)
        if re.search(r"~(?![01])", pointer):
            msg = "pointer has an invalid '~' escape"
            raise ValueError(msg)
        return pointer


class FactProbe(IdentifiedRecord):
    """A command whose single JSON value is the fact, read before and after the patch."""

    command: Text


class Candidate(Record):
    """Independent expectations for verifying a submitted patch."""

    base_revision: Revision
    patch: str
    check_id: Identifier

    @field_validator("patch", mode="plain")
    @classmethod
    def validate_patch_encoding(cls, patch: object) -> str:
        """Reject strings that cannot represent submitted Git patch bytes."""
        if not isinstance(patch, str) or not patch.strip():
            msg = "patch must be a nonempty string"
            raise ValueError(msg)
        try:
            patch.encode("utf-8", errors="surrogateescape")
        except UnicodeEncodeError as exc:
            msg = "patch must be encodable as UTF-8 with surrogateescape"
            raise ValueError(msg) from exc
        return patch

    @property
    def patch_bytes(self) -> bytes:
        """Return the exact submitted bytes without normalizing line endings."""
        return self.patch.encode("utf-8", errors="surrogateescape")


RecordT = TypeVar("RecordT", bound=IdentifiedRecord)


def _index(records: list[RecordT], collection: str) -> dict[str, RecordT]:
    indexed: dict[str, RecordT] = {}
    for record in records:
        if record.id in indexed:
            msg = f"{collection}: duplicate ID {record.id!r}"
            raise ValueError(msg)
        indexed[record.id] = record
    return indexed


def _check_references(references: list[str], known: Iterable[str], field: str) -> None:
    if len(set(references)) != len(references):
        msg = f"{field}: duplicate reference"
        raise ValueError(msg)
    missing = sorted(set(references).difference(known))
    if missing:
        msg = f"{field}: unknown IDs {', '.join(missing)}"
        raise ValueError(msg)


class PilotInputs(Record):
    """Versioned inputs shared by the impact and evidence consumers."""

    schema_version: Literal["software-factory-input-v0"]
    baseline: dict[Identifier, Fact]
    proposed: dict[Identifier, Fact]
    requirements: list[Requirement]
    decisions: list[Decision]
    checks: list[Check]
    prior_approvals: list[PriorApproval]
    candidate: Candidate
    fact_sources: list[FactSource] = Field(default_factory=list)
    fact_probes: list[FactProbe] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_references(self) -> PilotInputs:
        """Check ID uniqueness, references, and human approval scopes."""
        requirements = _index(self.requirements, "requirements")
        decisions = _index(self.decisions, "decisions")
        checks = _index(self.checks, "checks")
        _index(self.prior_approvals, "prior_approvals")
        sources = _index(self.fact_sources, "fact_sources")
        _check_references([self.candidate.check_id], checks, "candidate.check_id")
        probes = _index(self.fact_probes, "fact_probes")
        for fact_id in sorted(probes):
            if fact_id in sources:
                msg = f"fact_probes: {fact_id!r} also has a fact source"
                raise ValueError(msg)
            if fact_id in self.baseline or fact_id in self.proposed:
                msg = f"fact_probes: {fact_id!r} must not have a declared value"
                raise ValueError(msg)
        facts = self.baseline.keys() | self.proposed.keys() | sources.keys() | probes.keys()

        for decision in self.decisions:
            field = f"decisions[{decision.id}]"
            _check_references(decision.requirement_ids, requirements, f"{field}.requirement_ids")
            _check_references(decision.fact_ids, facts, f"{field}.fact_ids")
            _check_references(decision.check_ids, checks, f"{field}.check_ids")

        for approval in self.prior_approvals:
            field = f"prior_approvals[{approval.id}]"
            _check_references([approval.decision_id], decisions, f"{field}.decision_id")
            decision = decisions[approval.decision_id]
            if approval.reviewer_role != decision.reviewer_role:
                msg = f"{field}.reviewer_role must match decision {decision.id!r}"
                raise ValueError(msg)
            if approval.reviewed_inputs.keys() != set(decision.fact_ids):
                msg = f"{field}.reviewed_inputs must cover exactly {sorted(decision.fact_ids)}"
                raise ValueError(msg)
        return self


def _unique_keys(items: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            msg = f"duplicate JSON key {key!r}"
            raise ValueError(msg)
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    msg = f"{value} is not a valid JSON value"
    raise ValueError(msg)


def load_inputs(path: Path) -> PilotInputs:
    """Read a UTF-8 input file and raise InputError with the file and cause."""
    try:
        data = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=_reject_constant,
        )
        return PilotInputs.model_validate(data)
    except (OSError, ValueError) as exc:
        msg = f"{path}: {exc}"
        raise InputError(msg) from exc
