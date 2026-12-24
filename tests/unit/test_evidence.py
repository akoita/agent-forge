"""Signed run reports: statement, DSSE, keys, signing and the shared vectors (#850)."""

from __future__ import annotations

import base64
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("cryptography")

from agent_forge.config import EvidenceSettings
from agent_forge.evidence import dsse
from agent_forge.evidence.keys import (
    generate_private_key,
    load_private_key,
    load_private_key_file,
    load_public_key,
    private_key_pem,
)
from agent_forge.evidence.signing import (
    ENVELOPE_SUFFIX,
    sign_report,
    sign_saved_report,
)
from agent_forge.evidence.statement import (
    PATCH_SUBJECT,
    PREDICATE_TYPE,
    STATEMENT_TYPE,
    EvidenceError,
    build_statement,
    statement_bytes,
)
from agent_forge.evidence.verify import VerifyReason, verify_envelope

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "tests" / "fixtures" / "evidence"


def _load_generator() -> Any:
    spec = importlib.util.spec_from_file_location(
        "gen_evidence_vectors", ROOT / "scripts" / "gen_evidence_vectors.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cases() -> list[dict[str, Any]]:
    return json.loads((VECTORS / "vectors.json").read_text())["cases"]


def _report(name: str = "patch-run") -> dict[str, Any]:
    return json.loads((VECTORS / "reports" / f"{name}.json").read_text())


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c["name"])
def test_shared_vector(case: dict[str, Any]) -> None:
    keys = [load_public_key((VECTORS / k).read_bytes()) for k in case["keys"]]
    files = {Path(f).name: (VECTORS / f).read_bytes() for f in case["subject_files"]}
    outcome = verify_envelope(
        (VECTORS / case["envelope"]).read_text(),
        keys,
        subject_files=files,
        require_passed=case["require_passed"],
    )
    assert outcome.reason == case["expected_reason"], outcome.detail


def test_ed25519_vector_is_reproduced_byte_for_byte() -> None:
    generator = _load_generator()
    key = generator.keys()["ed25519"]
    envelope = sign_report(_report(), key)
    expected = json.loads((VECTORS / "envelopes" / "patch-ed25519.intoto.jsonl").read_text())
    assert envelope.to_dict() == expected


def test_committed_public_keys_match_the_seeds() -> None:
    generator = _load_generator()
    for name, key in generator.keys().items():
        assert (VECTORS / "keys" / f"{name}.pub").read_bytes() == key.public_key().to_pem()


def test_pae_matches_the_dsse_specification_example() -> None:
    # https://github.com/secure-systems-lab/dsse/blob/v1.0.2/protocol.md#test-vectors
    assert dsse.pae("http://example.com/HelloWorld", b"hello world") == (
        b"DSSEv1 29 http://example.com/HelloWorld 11 hello world"
    )


def test_statement_subjects_and_predicate() -> None:
    report = _report()
    statement = build_statement(report)
    assert statement["_type"] == STATEMENT_TYPE
    assert statement["predicateType"] == PREDICATE_TYPE
    assert statement["subject"] == [
        {"name": PATCH_SUBJECT, "digest": {"sha256": report["verification"]["patch_sha256"]}}
    ]
    signed_report = statement["predicate"]["run_report"]
    assert "repo_path" not in signed_report
    assert "artifacts" not in signed_report
    assert statement["predicate"]["omitted_fields"] == ["artifacts", "repo_path"]
    assert signed_report["verification"] == report["verification"]


def test_outputs_become_subjects() -> None:
    statement = build_statement(_report("outputs-run"))
    assert [s["name"] for s in statement["subject"]] == ["outputs/out/summary.json"]


def test_unknown_report_fields_are_signed_unchanged() -> None:
    report = _report("future-run")
    signed = build_statement(report)["predicate"]["run_report"]
    assert signed["verification"]["check_strength"] == report["verification"]["check_strength"]
    assert signed["check_integrity"] == {"verdict": "intact"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda r: r.update(schema_version="other"), "Expected a agent-forge-run-result-v1"),
        (lambda r: r.pop("verification"), "Only a verified run"),
        (lambda r: r["verification"].update(patch_sha256="0" * 64), "does not match"),
        (lambda r: r["verification"].pop("patch"), "no patch"),
    ],
)
def test_reports_that_cannot_be_signed(change: Any, message: str) -> None:
    report = _report()
    change(report)
    with pytest.raises(EvidenceError, match=message):
        build_statement(report)


def test_payload_is_canonical_ascii_json() -> None:
    payload = statement_bytes(build_statement(_report()))
    assert payload.isascii()
    assert json.loads(payload) == build_statement(_report())


@pytest.mark.parametrize("algorithm", ["ecdsa-p256", "ed25519"])
def test_sign_and_verify_round_trip(algorithm: str) -> None:
    key = generate_private_key(algorithm)  # type: ignore[arg-type]
    envelope = sign_report(_report(), key)
    assert envelope.signatures[0].keyid == key.keyid
    outcome = verify_envelope(envelope.to_json(), [key.public_key()], require_passed=True)
    assert outcome.verified, outcome.detail
    assert outcome.keyids == (key.keyid,)
    assert outcome.run_id == "run-0001"
    assert outcome.to_dict()["schema_version"] == "agent-forge-evidence-verification-v1"


def test_encrypted_private_key_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = generate_private_key()
    path = tmp_path / "signing.key"
    path.write_bytes(private_key_pem(key, b"s3cret"))
    monkeypatch.setenv("TEST_KEY_PASSWORD", "s3cret")
    assert load_private_key_file(path, "TEST_KEY_PASSWORD").keyid == key.keyid
    monkeypatch.setenv("TEST_KEY_PASSWORD", "wrong")
    with pytest.raises(EvidenceError, match="Cannot load the signing key"):
        load_private_key_file(path, "TEST_KEY_PASSWORD")


def test_unsupported_curve_is_refused() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    pem = ec.generate_private_key(ec.SECP384R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with pytest.raises(EvidenceError, match="P-256"):
        load_private_key(pem)


def test_envelope_json_shape() -> None:
    key = generate_private_key("ed25519")
    envelope = dsse.sign(b"{}", key)
    data = json.loads(envelope.to_json())
    assert data["payloadType"] == dsse.PAYLOAD_TYPE
    assert base64.b64decode(data["payload"]) == b"{}"
    assert dsse.Envelope.from_dict(data) == envelope


def _write_key(tmp_path: Path) -> tuple[Path, Any]:
    key = generate_private_key()
    path = tmp_path / "signing.key"
    path.write_bytes(private_key_pem(key))
    return path, key


def test_sign_saved_report_writes_envelope_next_to_report(tmp_path: Path) -> None:
    key_path, key = _write_key(tmp_path)
    report_path = tmp_path / "run.json"
    report_path.write_text(json.dumps(_report()))
    settings = EvidenceSettings(signing="key", signing_key=str(key_path))
    signed = sign_saved_report(report_path, settings)
    assert signed is not None
    assert signed.path == tmp_path / ("run.json" + ENVELOPE_SUFFIX)
    outcome = verify_envelope(signed.path.read_text(), [key.public_key()])
    assert outcome.verified, outcome.detail


def test_signing_off_writes_nothing(tmp_path: Path) -> None:
    report_path = tmp_path / "run.json"
    report_path.write_text(json.dumps(_report()))
    assert sign_saved_report(report_path, EvidenceSettings()) is None
    assert list(tmp_path.iterdir()) == [report_path]


def test_key_mode_needs_a_key(tmp_path: Path) -> None:
    report_path = tmp_path / "run.json"
    report_path.write_text(json.dumps(_report()))
    with pytest.raises(EvidenceError, match="signing_key"):
        sign_saved_report(report_path, EvidenceSettings(signing="key"))


def test_keyless_needs_an_identity_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("sigstore")
    import sigstore.oidc

    monkeypatch.delenv("SIGSTORE_ID_TOKEN", raising=False)
    monkeypatch.setattr(sigstore.oidc, "detect_credential", lambda *_a, **_k: None)
    report_path = tmp_path / "run.json"
    report_path.write_text(json.dumps(_report()))
    with pytest.raises(EvidenceError, match="identity token"):
        sign_saved_report(report_path, EvidenceSettings(signing="keyless"))


def test_keyless_signs_the_same_statement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("sigstore")
    import sigstore.models
    import sigstore.oidc
    import sigstore.sign

    seen: dict[str, Any] = {}

    class _Signer:
        def __enter__(self) -> _Signer:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def sign_dsse(self, statement: Any) -> Any:
            seen["payload"] = statement._contents
            return SimpleNamespace(to_json=lambda: '{"mediaType": "bundle"}')

    class _Context:
        @classmethod
        def from_trust_config(cls, trust: Any) -> _Context:
            seen["trust"] = trust
            return cls()

        def signer(self, token: Any, cache: bool = True) -> _Signer:
            seen["token"] = token
            return _Signer()

    monkeypatch.setenv("SIGSTORE_ID_TOKEN", "id-token")
    monkeypatch.setattr(sigstore.oidc, "IdentityToken", lambda raw: raw)
    monkeypatch.setattr(sigstore.models.ClientTrustConfig, "staging", classmethod(lambda _c: "stg"))
    monkeypatch.setattr(sigstore.sign, "SigningContext", _Context)
    report_path = tmp_path / "run.json"
    report_path.write_text(json.dumps(_report()))
    signed = sign_saved_report(
        report_path, EvidenceSettings(signing="keyless", keyless_staging=True)
    )
    assert signed is not None
    assert signed.path.name == "run.json.sigstore.json"
    assert seen["trust"] == "stg"
    assert seen["token"] == "id-token"  # noqa: S105 - a fake token
    assert seen["payload"] == statement_bytes(build_statement(_report()))


def test_tampered_predicate_fields_fail() -> None:
    key = generate_private_key()
    envelope = sign_report(_report(), key)
    statement = json.loads(envelope.payload)
    statement["predicate"]["run_report"]["verification"]["reason"] = "verified-by-hand"
    forged = dsse.Envelope(statement_bytes(statement), envelope.payload_type, envelope.signatures)
    outcome = verify_envelope(forged.to_json(), [key.public_key()])
    assert outcome.reason is VerifyReason.NO_VALID_SIGNATURE


@pytest.mark.parametrize(("name", "key"), [("patch-ecdsa", "ecdsa"), ("patch-ed25519", "ed25519")])
def test_standard_dsse_tooling_verifies_the_vectors(name: str, key: str) -> None:
    """securesystemslib, the in-toto reference library, accepts our envelopes."""
    pytest.importorskip("securesystemslib")
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    from securesystemslib.dsse import Envelope
    from securesystemslib.signer import SSlibKey

    ours = load_public_key((VECTORS / "keys" / f"{key}.pub").read_bytes())
    sslib_key = SSlibKey.from_crypto(
        load_pem_public_key((VECTORS / "keys" / f"{key}.pub").read_bytes()), keyid=ours.keyid
    )
    data = json.loads((VECTORS / "envelopes" / f"{name}.intoto.jsonl").read_text())
    accepted = Envelope.from_dict(data).verify([sslib_key], 1)
    assert list(accepted) == [ours.keyid]
    statement = json.loads(base64.b64decode(data["payload"]))
    assert statement["predicateType"] == PREDICATE_TYPE
