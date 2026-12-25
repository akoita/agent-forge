"""Signed run evidence: the run report as an in-toto statement in a DSSE envelope (#850).

Signing is opt-in. A run without a configured signer writes the same unsigned
report as before. The format is specified in
``docs/attestations/run-report-v1.md`` and shared with the Go verifier through
the test vectors in ``tests/fixtures/evidence/``.
"""

from agent_forge.evidence.dsse import (
    PAYLOAD_TYPE,
    Envelope,
    EnvelopeSignature,
    pae,
)
from agent_forge.evidence.statement import (
    PREDICATE_TYPE,
    STATEMENT_TYPE,
    EvidenceError,
    build_statement,
)
from agent_forge.evidence.verify import (
    VerificationOutcome,
    VerifyReason,
    verify_envelope,
)

__all__ = [
    "PAYLOAD_TYPE",
    "PREDICATE_TYPE",
    "STATEMENT_TYPE",
    "Envelope",
    "EnvelopeSignature",
    "EvidenceError",
    "VerificationOutcome",
    "VerifyReason",
    "build_statement",
    "pae",
    "verify_envelope",
]
