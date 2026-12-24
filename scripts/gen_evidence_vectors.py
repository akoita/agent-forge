#!/usr/bin/env python3
"""Regenerate the signed-evidence test vectors in ``tests/fixtures/evidence/`` (#850, #852).

The Python signer and the Go verifier (``forge-verify``) both read
``vectors.json``: each case names an envelope, the trusted public keys, the
options and the reason the verifier must return.

The test keys are derived from fixed seeds below, so no private key file is
committed. Ed25519 signatures are deterministic: ``tests/unit/test_evidence.py``
re-signs those cases and compares bytes. ECDSA signatures are random, so the
ECDSA envelopes change on each run but always verify.

Usage::

    python scripts/gen_evidence_vectors.py
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent_forge.evidence import dsse  # noqa: E402
from agent_forge.evidence.keys import PrivateKey, _keyid  # noqa: E402
from agent_forge.evidence.statement import (  # noqa: E402
    build_statement,
    statement_bytes,
)

OUT = ROOT / "tests" / "fixtures" / "evidence"

PATCH = (
    "diff --git a/app.py b/app.py\n"
    "--- a/app.py\n"
    "+++ b/app.py\n"
    "@@ -1 +1 @@\n"
    '-    return {"status": "error"}, 500\n'
    '+    return {"status": "ok"}, 200\n'
)


def seeded_key(algorithm: str, label: str) -> PrivateKey:
    """Return a test key derived from *label*; never use these keys for anything else."""
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519

    seed = hashlib.sha256(f"agent-forge evidence test vector: {label}".encode()).digest()
    key: Any
    if algorithm == "ed25519":
        key = ed25519.Ed25519PrivateKey.from_private_bytes(seed)
    else:
        order = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
        key = ec.derive_private_key(int.from_bytes(seed, "big") % (order - 1) + 1, ec.SECP256R1())
    return PrivateKey(key, algorithm, _keyid(key.public_key()))  # type: ignore[arg-type]


def keys() -> dict[str, PrivateKey]:
    """Return the named test keys."""
    return {
        "ecdsa": seeded_key("ecdsa-p256", "ecdsa"),
        "ed25519": seeded_key("ed25519", "ed25519"),
        "other": seeded_key("ecdsa-p256", "other"),
    }


def _report(**verification: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema_version": "agent-forge-run-result-v1",
        "run_id": "run-0001",
        "state": "completed",
        "task": "Fix the failing /health check to return 200 OK",
        "repo_path": "/home/example/project",
        "iterations": 4,
        "created_at": "2026-12-24T08:00:00+00:00",
        "completed_at": "2026-12-24T08:03:00+00:00",
        "duration_seconds": 180.0,
        "error": None,
        "total_tokens": {"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500},
        "artifacts": {"run_dir": "/home/example/.agent-forge/runs/run-0001"},
    }
    base["verification"] = {
        "base_revision": "0123456789abcdef0123456789abcdef01234567",
        "patch": PATCH,
        "reason": "verified",
        "command": "python -m pytest -q",
        "exit_code": 0,
        "stdout": "1 passed",
        "stderr": "",
        "kind": "patch",
        "artifacts": {},
        "patch_sha256": hashlib.sha256(PATCH.encode()).hexdigest(),
        **verification,
    }
    return base


def reports() -> dict[str, dict[str, Any]]:
    """Return the named run reports."""
    summary = b'{"total": 42}\n'
    outputs = _report(
        kind="artifacts",
        patch="",
        artifacts={"out/summary.json": {"bytes": len(summary), "sha256": _sha(summary)}},
    )
    outputs["verification"].pop("patch_sha256")
    future = _report(
        check_strength={"score": 0.8, "method": "mutation-on-diff", "mutants": 10, "killed": 8}
    )
    future["check_integrity"] = {"verdict": "intact"}
    future["schema_extra_note"] = "fields a newer agent-forge adds must still verify"
    return {
        "patch-run": _report(),
        "outputs-run": outputs,
        "failed-run": {
            **_report(reason="verification_failed", exit_code=1, stdout="1 failed"),
            "state": "failed",
        },
        "future-run": future,
    }


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _envelope(payload: bytes, signer: PrivateKey, payload_type: str = dsse.PAYLOAD_TYPE) -> dict:
    return dsse.sign(payload, signer, payload_type).to_dict()


def _flip(b64: str) -> str:
    raw = bytearray(base64.b64decode(b64))
    raw[len(raw) // 2] ^= 0x01
    return base64.b64encode(bytes(raw)).decode()


def _statement(report: dict[str, Any]) -> dict[str, Any]:
    return build_statement(report)


def build_cases(k: dict[str, PrivateKey], r: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:  # noqa: PLR0915
    """Return every vector case with its envelope content."""
    cases: list[dict[str, Any]] = []

    def add(name: str, envelope: Any, expected: str, **options: Any) -> None:
        cases.append(
            {
                "name": name,
                "envelope": envelope,
                "keys": options.pop("keys", ["ecdsa"]),
                "subject_files": options.pop("subject_files", []),
                "require_passed": options.pop("require_passed", False),
                "expected_reason": expected,
                "description": options.pop("description"),
            }
        )

    def payload(report_or_statement: dict[str, Any]) -> bytes:
        return statement_bytes(report_or_statement)

    patch_stmt = _statement(r["patch-run"])
    add(
        "patch-ecdsa",
        _envelope(payload(patch_stmt), k["ecdsa"]),
        "verified",
        description="A patch run signed with ECDSA P-256.",
    )
    add(
        "patch-ed25519",
        _envelope(payload(patch_stmt), k["ed25519"]),
        "verified",
        keys=["ed25519"],
        description="A patch run signed with Ed25519; the signature is deterministic.",
    )
    add(
        "outputs-ecdsa",
        _envelope(payload(_statement(r["outputs-run"])), k["ecdsa"]),
        "verified",
        description="A run whose result is files: one subject per declared output.",
    )
    add(
        "future-fields",
        _envelope(payload(_statement(r["future-run"])), k["ecdsa"]),
        "verified",
        description="Report fields the verifier does not know (check strength) still verify.",
    )
    failed = _envelope(payload(_statement(r["failed-run"])), k["ecdsa"])
    add("failed-run", failed, "verified", description="A failed check is still valid evidence.")
    add(
        "failed-run-require-passed",
        failed,
        "check_not_passed",
        require_passed=True,
        description="With require_passed, a failed check fails verification.",
    )
    add(
        "subject-file-match",
        _envelope(payload(patch_stmt), k["ecdsa"]),
        "verified",
        subject_files=["change.patch"],
        description="The patch file on disk matches the signed subject.",
    )
    add(
        "subject-file-mismatch",
        _envelope(payload(patch_stmt), k["ecdsa"]),
        "subject_file_mismatch",
        subject_files=["other.patch"],
        description="A file that is not a signed subject fails.",
    )
    good = _envelope(payload(patch_stmt), k["ecdsa"])
    add(
        "untrusted-key",
        good,
        "no_valid_signature",
        keys=["other"],
        description="Signed by a key the verifier does not trust.",
    )
    add(
        "wrong-keyid",
        {**good, "signatures": [{**good["signatures"][0], "keyid": "not-the-key"}]},
        "no_valid_signature",
        keys=["other", "ecdsa"],
        description="A signature is checked only against the key its keyid names.",
    )
    add(
        "empty-keyid",
        {**good, "signatures": [{**good["signatures"][0], "keyid": ""}]},
        "verified",
        keys=["other", "ecdsa"],
        description="A signature without a keyid is checked against every trusted key.",
    )
    tampered_report = copy.deepcopy(patch_stmt)
    tampered_report["predicate"]["run_report"]["state"] = "completed-and-approved"
    add(
        "tampered-payload",
        {**good, "payload": base64.b64encode(payload(tampered_report)).decode()},
        "no_valid_signature",
        description="The statement was edited after signing.",
    )
    add(
        "tampered-signature",
        {
            **good,
            "signatures": [{**good["signatures"][0], "sig": _flip(good["signatures"][0]["sig"])}],
        },
        "no_valid_signature",
        description="One bit of the signature was flipped.",
    )
    bad = {**good, "signatures": [{"keyid": "", "sig": _flip(good["signatures"][0]["sig"])}]}
    add(
        "one-good-signature",
        {**good, "signatures": [*bad["signatures"], *good["signatures"]]},
        "verified",
        description="One invalid and one valid signature: the valid one is enough.",
    )
    add("not-json", "this is not an envelope", "malformed_envelope", description="Not JSON.")
    add(
        "bad-base64",
        {**good, "payload": "***"},
        "malformed_envelope",
        description="The payload is not base64.",
    )
    add(
        "wrong-payload-type",
        _envelope(payload(patch_stmt), k["ecdsa"], "text/plain"),
        "wrong_payload_type",
        description="Correctly signed, but the payload type is not in-toto.",
    )
    add(
        "payload-not-json",
        _envelope(b"not a statement", k["ecdsa"]),
        "malformed_statement",
        description="Correctly signed, but the payload is not JSON.",
    )
    wrong_type = {**patch_stmt, "_type": "https://in-toto.io/Statement/v0.1"}
    add(
        "wrong-statement-type",
        _envelope(payload(wrong_type), k["ecdsa"]),
        "wrong_statement_type",
        description="An in-toto v0.1 statement.",
    )
    wrong_predicate = {**patch_stmt, "predicateType": "https://slsa.dev/provenance/v1"}
    add(
        "wrong-predicate-type",
        _envelope(payload(wrong_predicate), k["ecdsa"]),
        "wrong_predicate_type",
        description="A statement of another kind.",
    )
    wrong_digest = copy.deepcopy(patch_stmt)
    wrong_digest["subject"][0]["digest"]["sha256"] = "0" * 64
    add(
        "subject-digest-mismatch",
        _envelope(payload(wrong_digest), k["ecdsa"]),
        "subject_mismatch",
        description="The signed subject digest is not the digest of the report's patch.",
    )
    extra_subject = copy.deepcopy(patch_stmt)
    extra_subject["subject"].append({"name": "outputs/x", "digest": {"sha256": "1" * 64}})
    add(
        "extra-subject",
        _envelope(payload(extra_subject), k["ecdsa"]),
        "subject_mismatch",
        description="A subject the report does not name.",
    )
    no_report = {**patch_stmt, "predicate": {"something_else": True}}
    add(
        "missing-run-report",
        _envelope(payload(no_report), k["ecdsa"]),
        "malformed_statement",
        description="The predicate has no run_report.",
    )
    return cases


def main() -> int:
    """Write keys, reports, envelopes and vectors.json."""
    k, r = keys(), reports()
    (OUT / "keys").mkdir(parents=True, exist_ok=True)
    (OUT / "reports").mkdir(exist_ok=True)
    (OUT / "envelopes").mkdir(exist_ok=True)
    (OUT / "files").mkdir(exist_ok=True)
    for name, key in k.items():
        (OUT / "keys" / f"{name}.pub").write_bytes(key.public_key().to_pem())
    for name, report in r.items():
        (OUT / "reports" / f"{name}.json").write_text(json.dumps(report, indent=2) + "\n")
    (OUT / "files" / "change.patch").write_text(PATCH)
    (OUT / "files" / "other.patch").write_text(PATCH + "+# extra line\n")
    vectors = []
    for case in build_cases(k, r):
        envelope = case.pop("envelope")
        path = OUT / "envelopes" / f"{case['name']}.intoto.jsonl"
        text = (
            envelope if isinstance(envelope, str) else json.dumps(envelope, separators=(",", ":"))
        )
        path.write_text(text + "\n")
        vectors.append(
            {
                **case,
                "envelope": f"envelopes/{path.name}",
                "keys": [f"keys/{name}.pub" for name in case["keys"]],
                "subject_files": [f"files/{name}" for name in case["subject_files"]],
            }
        )
    (OUT / "vectors.json").write_text(
        json.dumps(
            {"schema_version": "agent-forge-evidence-vectors-v1", "cases": vectors}, indent=2
        )
        + "\n"
    )
    print(f"Wrote {len(vectors)} cases to {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
