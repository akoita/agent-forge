"""Verify a signed run report offline.

The checks run in a fixed order and stop at the first failure. The order and
the reason codes are shared with the Go verifier (``forge-verify``, #852)
through ``tests/fixtures/evidence/vectors.json``.

1. The envelope parses (``malformed_envelope``).
2. Its payload type is in-toto (``wrong_payload_type``).
3. A trusted key signed it (``no_valid_signature``).
4. The payload is a JSON in-toto v1 statement (``malformed_statement``,
   ``wrong_statement_type``) with this project's predicate type
   (``wrong_predicate_type``) and a run report inside.
5. The subjects are exactly the patch and outputs the report names, with the
   same digests (``subject_mismatch``).
6. Each file the caller gives matches a subject (``subject_file_mismatch``).
7. When asked, the run's check passed (``check_not_passed``).

Fields the verifier does not know are ignored, so newer reports still verify.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from agent_forge.evidence.dsse import PAYLOAD_TYPE, Envelope, verified_keyids
from agent_forge.evidence.statement import (
    PREDICATE_TYPE,
    STATEMENT_TYPE,
    EvidenceError,
    build_statement,
    sha256_hex,
)

if TYPE_CHECKING:
    from agent_forge.evidence.keys import PublicKey

RESULT_SCHEMA = "agent-forge-evidence-verification-v1"


class VerifyReason(StrEnum):
    """Why verification ended where it did."""

    VERIFIED = "verified"
    MALFORMED_ENVELOPE = "malformed_envelope"
    WRONG_PAYLOAD_TYPE = "wrong_payload_type"
    NO_VALID_SIGNATURE = "no_valid_signature"
    MALFORMED_STATEMENT = "malformed_statement"
    WRONG_STATEMENT_TYPE = "wrong_statement_type"
    WRONG_PREDICATE_TYPE = "wrong_predicate_type"
    SUBJECT_MISMATCH = "subject_mismatch"
    SUBJECT_FILE_MISMATCH = "subject_file_mismatch"
    CHECK_NOT_PASSED = "check_not_passed"


@dataclass(frozen=True)
class VerificationOutcome:
    """The result of verifying one envelope."""

    reason: VerifyReason
    detail: str = ""
    keyids: tuple[str, ...] = ()
    subjects: tuple[dict[str, Any], ...] = ()
    run_id: str | None = None
    run_state: str | None = None
    check_reason: str | None = None

    @property
    def verified(self) -> bool:
        """Return whether every check passed."""
        return self.reason is VerifyReason.VERIFIED

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON result shared with ``forge-verify``."""
        return {
            "schema_version": RESULT_SCHEMA,
            "verified": self.verified,
            "reason": str(self.reason),
            "detail": self.detail,
            "keyids": list(self.keyids),
            "subjects": list(self.subjects),
            "run_id": self.run_id,
            "run_state": self.run_state,
            "check_reason": self.check_reason,
        }


@dataclass
class _Context:
    keyids: tuple[str, ...] = ()
    subjects: tuple[dict[str, Any], ...] = ()
    report: dict[str, Any] = field(default_factory=dict)

    def fail(self, reason: VerifyReason, detail: str) -> VerificationOutcome:
        verification = self.report.get("verification")
        return VerificationOutcome(
            reason=reason,
            detail=detail,
            keyids=self.keyids,
            subjects=self.subjects,
            run_id=self.report.get("run_id"),
            run_state=self.report.get("state"),
            check_reason=verification.get("reason") if isinstance(verification, dict) else None,
        )


def _subject_pairs(subjects: object) -> set[tuple[str, str]] | None:
    if not isinstance(subjects, list) or not subjects:
        return None
    pairs: set[tuple[str, str]] = set()
    for entry in subjects:
        if not isinstance(entry, dict):
            return None
        name, digest = entry.get("name"), entry.get("digest")
        if not isinstance(name, str) or not isinstance(digest, dict):
            return None
        value = digest.get("sha256")
        if not isinstance(value, str):
            return None
        pairs.add((name, value))
    return pairs


def _check_statement(payload: bytes, ctx: _Context) -> VerificationOutcome | None:
    try:
        statement = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        return ctx.fail(VerifyReason.MALFORMED_STATEMENT, f"The payload is not JSON: {exc}")
    if not isinstance(statement, dict):
        return ctx.fail(VerifyReason.MALFORMED_STATEMENT, "The payload is not a JSON object.")
    if statement.get("_type") != STATEMENT_TYPE:
        return ctx.fail(
            VerifyReason.WRONG_STATEMENT_TYPE, f"Statement type is {statement.get('_type')!r}."
        )
    if statement.get("predicateType") != PREDICATE_TYPE:
        return ctx.fail(
            VerifyReason.WRONG_PREDICATE_TYPE,
            f"Predicate type is {statement.get('predicateType')!r}.",
        )
    predicate = statement.get("predicate")
    report = predicate.get("run_report") if isinstance(predicate, dict) else None
    signed = _subject_pairs(statement.get("subject"))
    if not isinstance(report, dict) or signed is None:
        return ctx.fail(
            VerifyReason.MALFORMED_STATEMENT, "The statement needs subjects and a run_report."
        )
    ctx.report = report
    ctx.subjects = tuple(statement["subject"])
    try:
        expected = _subject_pairs(build_statement(report)["subject"]) or set()
    except EvidenceError as exc:
        return ctx.fail(VerifyReason.SUBJECT_MISMATCH, str(exc))
    if signed != expected:
        return ctx.fail(
            VerifyReason.SUBJECT_MISMATCH,
            "The subjects differ from the patch and outputs the report names.",
        )
    return None


def verify_envelope(
    data: str | bytes,
    keys: list[PublicKey],
    *,
    subject_files: dict[str, bytes] | None = None,
    require_passed: bool = False,
) -> VerificationOutcome:
    """Verify a DSSE envelope that carries a run report.

    Args:
        data: The envelope JSON.
        keys: Trusted public keys; any one valid signature is enough.
        subject_files: Files to match against the subjects, by display name.
            Each file's SHA-256 must equal some subject's digest.
        require_passed: Fail unless the report's check passed (``verified``).
    """
    ctx = _Context()
    try:
        text = data.decode("utf-8") if isinstance(data, bytes) else data
        envelope = Envelope.from_json(text.strip().splitlines()[0] if text.strip() else text)
    except (EvidenceError, UnicodeDecodeError) as exc:
        return ctx.fail(VerifyReason.MALFORMED_ENVELOPE, str(exc))
    if envelope.payload_type != PAYLOAD_TYPE:
        return ctx.fail(
            VerifyReason.WRONG_PAYLOAD_TYPE, f"Payload type is {envelope.payload_type!r}."
        )
    ctx.keyids = tuple(verified_keyids(envelope, keys))
    if not ctx.keyids:
        return ctx.fail(VerifyReason.NO_VALID_SIGNATURE, "No trusted key signed this envelope.")
    failure = _check_statement(envelope.payload, ctx)
    if failure is not None:
        return failure
    digests = {s["digest"]["sha256"] for s in ctx.subjects}
    for name, content in sorted((subject_files or {}).items()):
        if sha256_hex(content) not in digests:
            return ctx.fail(
                VerifyReason.SUBJECT_FILE_MISMATCH, f"{name} matches no signed subject."
            )
    verification = ctx.report["verification"]
    if require_passed and verification.get("reason") != "verified":
        return ctx.fail(
            VerifyReason.CHECK_NOT_PASSED,
            f"The run's check ended {verification.get('reason')!r}, not 'verified'.",
        )
    return ctx.fail(VerifyReason.VERIFIED, "Signature, statement and subjects are valid.")
