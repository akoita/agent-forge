"""Sign a run report with a local key or keylessly through Sigstore.

``key`` writes a DSSE envelope as ``<report>.intoto.jsonl``. ``keyless`` asks
Sigstore for a short-lived certificate bound to an OpenID Connect identity
and writes a Sigstore bundle as ``<report>.sigstore.json``; the bundle holds
the same DSSE envelope and a transparency-log entry.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.evidence import dsse
from agent_forge.evidence.keys import load_private_key_file
from agent_forge.evidence.statement import EvidenceError, build_statement, statement_bytes

if TYPE_CHECKING:
    from agent_forge.config import EvidenceSettings
    from agent_forge.evidence.keys import Signer

ENVELOPE_SUFFIX = ".intoto.jsonl"
BUNDLE_SUFFIX = ".sigstore.json"
ID_TOKEN_ENV = "SIGSTORE_ID_TOKEN"  # noqa: S105 - the variable's name, not a secret


@dataclass(frozen=True)
class SignedEvidence:
    """Where a signed report was written and how it was signed."""

    path: Path
    mode: str
    keyid: str = ""


def sign_report(report: dict[str, Any], signer: Signer) -> dsse.Envelope:
    """Return a DSSE envelope over the in-toto statement for *report*."""
    return dsse.sign(statement_bytes(build_statement(report)), signer)


def sign_report_keyless(report: dict[str, Any], *, staging: bool = False) -> str:
    """Return a Sigstore bundle (JSON) over the in-toto statement for *report*.

    The identity token comes from ``SIGSTORE_ID_TOKEN`` or the CI environment
    (GitHub Actions, GitLab, Buildkite, Google Cloud). An interactive browser
    sign-in is never started, because a run may have no person watching it.

    Raises:
        EvidenceError: The ``evidence`` extra is missing or no identity token is available.
    """
    statement = build_statement(report)
    try:
        from sigstore.dsse import Statement
        from sigstore.models import ClientTrustConfig
        from sigstore.oidc import IdentityToken, detect_credential
        from sigstore.sign import SigningContext
    except ImportError as exc:
        msg = "Keyless signing needs the 'evidence' extra: pip install 'agent-forge[evidence]'"
        raise EvidenceError(msg) from exc
    raw = os.environ.get(ID_TOKEN_ENV) or detect_credential()
    if not raw:
        msg = (
            f"Keyless signing needs an identity token: set {ID_TOKEN_ENV}, "
            "or run in a CI job that provides one (GitHub Actions needs 'id-token: write')."
        )
        raise EvidenceError(msg)
    trust = ClientTrustConfig.staging() if staging else ClientTrustConfig.production()
    context = SigningContext.from_trust_config(trust)
    with context.signer(IdentityToken(raw), cache=True) as signer:
        bundle = signer.sign_dsse(Statement(statement_bytes(statement)))
    return str(bundle.to_json())


def sign_saved_report(
    report_path: Path, settings: EvidenceSettings, *, output: Path | None = None
) -> SignedEvidence | None:
    """Sign the report saved at *report_path* as *settings* say.

    Returns ``None`` when signing is off.

    Raises:
        EvidenceError: The report cannot be signed or the signer cannot be used.
    """
    if settings.signing == "off":
        return None
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        msg = f"Cannot read the run report {report_path}: {exc}"
        raise EvidenceError(msg) from exc
    if not isinstance(report, dict):
        msg = f"The run report {report_path} is not a JSON object."
        raise EvidenceError(msg)
    return sign_report_payload(report, report_path, settings, output=output)


def sign_report_payload(
    report: dict[str, Any],
    report_path: Path,
    settings: EvidenceSettings,
    *,
    output: Path | None = None,
) -> SignedEvidence | None:
    """Sign an in-memory *report* and write the result next to *report_path*."""
    if settings.signing == "off":
        return None
    if settings.signing == "keyless":
        target = output or report_path.with_name(report_path.name + BUNDLE_SUFFIX)
        bundle = sign_report_keyless(report, staging=settings.keyless_staging)
        target.write_text(bundle + "\n", encoding="utf-8")
        return SignedEvidence(target, "keyless")
    if not settings.signing_key:
        msg = "evidence.signing = 'key' needs evidence.signing_key (a PEM private key path)."
        raise EvidenceError(msg)
    key = load_private_key_file(Path(settings.signing_key).expanduser(), settings.key_password_env)
    envelope = sign_report(report, key)
    target = output or report_path.with_name(report_path.name + ENVELOPE_SUFFIX)
    target.write_text(envelope.to_json() + "\n", encoding="utf-8")
    return SignedEvidence(target, "key", key.keyid)
