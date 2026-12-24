"""Build the in-toto statement that carries a run report.

The statement's subjects are the things the run produced and checked: the
patch (``change.patch``) and each declared output (``outputs/<path>``). The
predicate holds the run report, minus fields that only name paths on the
machine that ran it. Unknown report fields pass through unchanged, so a field
added to the report later (for example a check-strength score) is signed
without a format change.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = (
    "https://github.com/akoita/agent-forge/blob/main/docs/attestations/run-report-v1.md"
)
REPORT_SCHEMA = "agent-forge-run-result-v1"
PATCH_SUBJECT = "change.patch"
OUTPUT_SUBJECT_PREFIX = "outputs/"

HOST_LOCAL_FIELDS: tuple[str, ...] = ("artifacts", "repo_path")
"""Top-level report fields left out of the predicate: they name local paths."""


class EvidenceError(ValueError):
    """A report cannot be turned into signed evidence, or a key cannot be used."""


def sha256_hex(data: bytes) -> str:
    """Return the lowercase hex SHA-256 of *data*."""
    return hashlib.sha256(data).hexdigest()


def patch_bytes(patch: str) -> bytes:
    """Return the patch bytes exactly as the run wrote them to ``change.patch``."""
    return patch.encode("utf-8", errors="surrogateescape")


def _subjects(verification: dict[str, Any]) -> list[dict[str, Any]]:
    subjects: list[dict[str, Any]] = []
    if verification.get("kind", "patch") == "patch":
        patch = verification.get("patch")
        if not isinstance(patch, str):
            msg = "The report's verification has no patch to attest."
            raise EvidenceError(msg)
        digest = sha256_hex(patch_bytes(patch))
        recorded = verification.get("patch_sha256")
        if recorded is not None and recorded != digest:
            msg = "The report's patch_sha256 does not match its patch."
            raise EvidenceError(msg)
        subjects.append({"name": PATCH_SUBJECT, "digest": {"sha256": digest}})
    outputs = verification.get("artifacts")
    if isinstance(outputs, dict):
        for path in sorted(outputs):
            entry = outputs[path]
            output_digest = entry.get("sha256") if isinstance(entry, dict) else None
            if not isinstance(output_digest, str):
                msg = f"The report's output {path!r} has no SHA-256."
                raise EvidenceError(msg)
            subjects.append(
                {"name": OUTPUT_SUBJECT_PREFIX + path, "digest": {"sha256": output_digest}}
            )
    if not subjects:
        msg = "The report names nothing to attest: no patch and no outputs."
        raise EvidenceError(msg)
    return subjects


def build_statement(report: dict[str, Any]) -> dict[str, Any]:
    """Return the in-toto v1 statement for a saved ``agent-forge-run-result-v1`` report.

    Only a report with a ``verification`` section can be signed: without a
    check there is no checked change to attest.

    Raises:
        EvidenceError: The report has the wrong schema, no verification, or
            inconsistent digests.
    """
    if report.get("schema_version") != REPORT_SCHEMA:
        msg = f"Expected a {REPORT_SCHEMA} report, got {report.get('schema_version')!r}."
        raise EvidenceError(msg)
    verification = report.get("verification")
    if not isinstance(verification, dict):
        msg = "Only a verified run can be signed: run with --verify-command."
        raise EvidenceError(msg)
    predicate_report = {k: v for k, v in report.items() if k not in HOST_LOCAL_FIELDS}
    return {
        "_type": STATEMENT_TYPE,
        "subject": _subjects(verification),
        "predicateType": PREDICATE_TYPE,
        "predicate": {
            "run_report": predicate_report,
            "omitted_fields": [k for k in HOST_LOCAL_FIELDS if k in report],
        },
    }


def statement_bytes(statement: dict[str, Any]) -> bytes:
    """Serialize a statement as the DSSE payload: compact, sorted keys, ASCII."""
    return json.dumps(statement, sort_keys=True, separators=(",", ":")).encode("ascii")
