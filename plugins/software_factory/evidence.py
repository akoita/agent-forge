"""Match a saved Verified Run report against the candidate's expected inputs.

The report is read as data. Its command is never executed, and the result
never changes a human approval. Matching unsigned evidence shows what the
file claims about the candidate, not that the file is authentic.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

    from plugins.software_factory.inputs import PilotInputs

RUN_REPORT_VERSION = "agent-forge-run-result-v1"
EVIDENCE_LABEL = "unsigned"


class EvidenceError(ValueError):
    """A saved report file could not be read or parsed as JSON."""


class CheckStatus(StrEnum):
    """Whether a required technical check is cleared by the saved evidence."""

    SATISFIED = "satisfied"
    BLOCKED = "blocked"
    NOT_EVALUATED = "not_evaluated"


class CheckReason(StrEnum):
    """Why a check has its status."""

    VERIFIED = "verified"
    MISSING = "missing"
    MALFORMED = "malformed"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"
    MISMATCH = "mismatch"
    NO_EVIDENCE_FOR_CHECK = "no_evidence_for_check"


@dataclass(frozen=True)
class CheckResult:
    """The evaluated state of one required check."""

    check_id: str
    status: CheckStatus
    reason: CheckReason
    detail: str
    mismatches: tuple[str, ...] = ()

    @property
    def satisfied(self) -> bool:
        """Return whether the check is cleared."""
        return self.status is CheckStatus.SATISFIED

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready mapping labeled with the evidence trust level."""
        return {
            "check_id": self.check_id,
            "status": str(self.status),
            "reason": str(self.reason),
            "detail": self.detail,
            "mismatches": list(self.mismatches),
            "evidence": EVIDENCE_LABEL,
        }


class _Blocked(Exception):  # noqa: N818 - internal control flow, never raised to callers
    def __init__(self, reason: CheckReason, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def load_report(path: Path) -> object:
    """Read a saved report as JSON without interpreting it.

    Raises:
        EvidenceError: The file is unreadable or is not JSON.
    """
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        msg = f"{path}: {exc}"
        raise EvidenceError(msg) from exc


def _field(record: object, key: str, where: str) -> object:
    if not isinstance(record, dict) or key not in record:
        raise _Blocked(CheckReason.MALFORMED, f"{where}.{key} is missing")
    return record[key]


def _validate(report: object) -> dict[str, Any]:
    """Return the verification record of a successful patch report or raise _Blocked."""
    version = _field(report, "schema_version", "report")
    if version != RUN_REPORT_VERSION:
        raise _Blocked(CheckReason.UNSUPPORTED, f"schema_version {version!r} is not supported")
    state = _field(report, "state", "report")
    if state != "completed":
        raise _Blocked(CheckReason.FAILED, f"run state is {state!r}, not 'completed'")
    verification = _field(report, "verification", "report")
    if not isinstance(verification, dict):
        raise _Blocked(CheckReason.MALFORMED, "report.verification is not an object")
    _validate_verification(verification)
    if isinstance(report, dict) and "completion_contract" in report:
        passed = _field(report["completion_contract"], "passed", "completion_contract")
        if passed is not True:
            raise _Blocked(CheckReason.FAILED, "completion contract did not pass")
    return verification


def _validate_verification(verification: dict[str, Any]) -> None:
    kind = _field(verification, "kind", "verification")
    if kind != "patch":
        raise _Blocked(CheckReason.UNSUPPORTED, f"verification kind {kind!r} is not 'patch'")
    for key in ("base_revision", "patch", "command"):
        if not isinstance(_field(verification, key, "verification"), str):
            raise _Blocked(CheckReason.MALFORMED, f"verification.{key} is not a string")
    if not verification["patch"].strip():
        raise _Blocked(CheckReason.FAILED, "verification.patch is empty")
    reason = _field(verification, "reason", "verification")
    if reason != "verified":
        raise _Blocked(CheckReason.FAILED, f"verification reason is {reason!r}")
    exit_code = _field(verification, "exit_code", "verification")
    if type(exit_code) is not int or exit_code != 0:
        raise _Blocked(CheckReason.FAILED, f"verification exit_code is {exit_code!r}, not 0")


def _patch_bytes(patch: str) -> bytes | None:
    try:
        return patch.encode("utf-8", errors="surrogateescape")
    except UnicodeEncodeError:
        return None


def match_report(inputs: PilotInputs, report: object | None) -> CheckResult:
    """Compare a parsed report with the candidate and its approved check command.

    Args:
        inputs: Validated pilot inputs. The expectations come from
            ``inputs.candidate`` and the check it selects, never from the report.
        report: The parsed report, or ``None`` when no report was supplied.

    Returns:
        The candidate check's result. A mismatch names every differing input.
    """
    candidate = inputs.candidate
    check_id = candidate.check_id
    if report is None:
        return CheckResult(check_id, CheckStatus.BLOCKED, CheckReason.MISSING, "no report given")
    try:
        verification = _validate(report)
    except _Blocked as blocked:
        return CheckResult(check_id, CheckStatus.BLOCKED, blocked.reason, blocked.detail)

    command = next(check.command for check in inputs.checks if check.id == check_id)
    mismatches = []
    if verification["base_revision"] != candidate.base_revision:
        mismatches.append("base_revision")
    if _patch_bytes(verification["patch"]) != candidate.patch_bytes:
        mismatches.append("patch")
    if verification["command"] != command:
        mismatches.append("command")
    if mismatches:
        detail = "report differs from the candidate in " + ", ".join(mismatches)
        return CheckResult(
            check_id, CheckStatus.BLOCKED, CheckReason.MISMATCH, detail, tuple(mismatches)
        )
    detail = "report matches the candidate revision, patch and approved command"
    return CheckResult(check_id, CheckStatus.SATISFIED, CheckReason.VERIFIED, detail)


def evaluate_checks(inputs: PilotInputs, report: object | None) -> tuple[CheckResult, ...]:
    """Evaluate every check that some decision requires, sorted by check ID.

    The candidate carries one check and one report. Every other required check
    is reported as not evaluated, which blocks like a failed check.
    """
    required = {check_id for decision in inputs.decisions for check_id in decision.check_ids}
    required.add(inputs.candidate.check_id)
    results = []
    for check_id in sorted(required):
        if check_id == inputs.candidate.check_id:
            results.append(match_report(inputs, report))
        else:
            results.append(
                CheckResult(
                    check_id,
                    CheckStatus.NOT_EVALUATED,
                    CheckReason.NO_EVIDENCE_FOR_CHECK,
                    "the candidate carries evidence for another check",
                )
            )
    return tuple(results)
