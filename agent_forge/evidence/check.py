"""Check signed run evidence: with ``forge-verify`` when installed, else in Python (#852).

``forge-verify`` is the standalone Go verifier in ``tools/forge-verify``. It
checks key-signed envelopes and keyless Sigstore bundles. Without it, key-signed
envelopes are checked by :mod:`agent_forge.evidence.verify`, which follows the
same order and reason codes; keyless bundles need ``forge-verify``.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_forge.evidence.statement import EvidenceError
from agent_forge.host_programs import find_program

VERIFIER_NAME = "forge-verify"
VERIFIER_ENV = "AGENT_FORGE_FORGE_VERIFY"
EXIT_VERIFIED, EXIT_NOT_VERIFIED, EXIT_USAGE = 0, 1, 2


@dataclass
class CheckRequest:
    """What to verify and what to require."""

    path: Path
    keys: list[Path] = field(default_factory=list)
    subject_files: list[Path] = field(default_factory=list)
    require_passed: bool = False
    oidc_issuer: str = ""
    oidc_issuer_regexp: str = ""
    identity: str = ""
    identity_regexp: str = ""
    trusted_root: Path | None = None


@dataclass(frozen=True)
class CheckResult:
    """The verifier's JSON result, its exit code and which verifier ran."""

    result: dict[str, Any]
    exit_code: int
    verifier: str


def find_verifier() -> str | None:
    """Return the ``forge-verify`` binary: ``AGENT_FORGE_FORGE_VERIFY``, else ``PATH``."""
    configured = os.environ.get(VERIFIER_ENV, "").strip()
    if configured:
        return configured if Path(configured).is_file() else None
    return find_program(VERIFIER_NAME)


def _is_bundle(text: str) -> bool:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return False
    media = data.get("mediaType") if isinstance(data, dict) else None
    return isinstance(media, str) and media.startswith("application/vnd.dev.sigstore.bundle")


def _binary_args(request: CheckRequest) -> list[str]:
    args: list[str] = []
    for key in request.keys:
        args += ["--key", str(key)]
    for path in request.subject_files:
        args += ["--subject-file", str(path)]
    if request.require_passed:
        args.append("--require-passed")
    for flag, value in (
        ("--certificate-oidc-issuer", request.oidc_issuer),
        ("--certificate-oidc-issuer-regexp", request.oidc_issuer_regexp),
        ("--certificate-identity", request.identity),
        ("--certificate-identity-regexp", request.identity_regexp),
    ):
        if value:
            args += [flag, value]
    if request.trusted_root is not None:
        args += ["--trusted-root", str(request.trusted_root)]
    return [*args, str(request.path)]


def _run_binary(binary: str, args: list[str], refused: str) -> CheckResult:
    completed = subprocess.run(  # noqa: S603 - fixed binary, argument list, no shell
        [binary, "--format", "json", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if completed.returncode == EXIT_USAGE:
        raise EvidenceError(completed.stderr.strip() or refused)
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        msg = f"forge-verify printed no JSON result: {completed.stderr.strip()}"
        raise EvidenceError(msg) from exc
    return CheckResult(result, completed.returncode, VERIFIER_NAME)


def check_with_binary(binary: str, request: CheckRequest) -> CheckResult:
    """Run ``forge-verify`` and return its result.

    Raises:
        EvidenceError: The verifier refused its input (exit 2) or printed no JSON.
    """
    return _run_binary(binary, _binary_args(request), "forge-verify refused its input.")


def check_in_python(request: CheckRequest) -> CheckResult:
    """Verify a key-signed envelope with the built-in verifier.

    Raises:
        EvidenceError: The input is a keyless bundle, no key was given or a file cannot be read.
    """
    from agent_forge.evidence.keys import load_public_key
    from agent_forge.evidence.verify import verify_envelope

    try:
        text = request.path.read_text(encoding="utf-8")
        keys = [load_public_key(path.read_bytes()) for path in request.keys]
        files = {path.name: path.read_bytes() for path in request.subject_files}
    except OSError as exc:
        msg = f"Cannot read {exc.filename}: {exc.strerror}"
        raise EvidenceError(msg) from exc
    if _is_bundle(text):
        msg = (
            "This is a keyless Sigstore bundle. Install forge-verify to check it "
            "(see docs/features/signed-evidence.md)."
        )
        raise EvidenceError(msg)
    if not keys:
        msg = "A key-signed envelope needs at least one --key."
        raise EvidenceError(msg)
    outcome = verify_envelope(
        text, keys, subject_files=files, require_passed=request.require_passed
    )
    code = EXIT_VERIFIED if outcome.verified else EXIT_NOT_VERIFIED
    return CheckResult(outcome.to_dict(), code, "python")


def check_evidence(request: CheckRequest, *, prefer_binary: bool = True) -> CheckResult:
    """Verify with ``forge-verify`` when it is installed and wanted, else in Python."""
    binary = find_verifier() if prefer_binary else None
    if binary is not None:
        return check_with_binary(binary, request)
    return check_in_python(request)


@dataclass
class ChainRequest:
    """A chain folder to verify and what to require (#851)."""

    folder: Path
    keys: list[Path] = field(default_factory=list)
    approver_keys: list[Path] = field(default_factory=list)
    require_approval: bool = False


def check_chain_with_binary(binary: str, request: ChainRequest) -> CheckResult:
    """Run ``forge-verify`` on a chain folder and return its result.

    Raises:
        EvidenceError: The verifier refused its input (exit 2) or printed no JSON.
    """
    args: list[str] = []
    for key in request.keys:
        args += ["--key", str(key)]
    for key in request.approver_keys:
        args += ["--approver-key", str(key)]
    if request.require_approval:
        args.append("--require-approval")
    refused = "forge-verify refused the chain. An older forge-verify cannot read chains."
    return _run_binary(binary, [*args, str(request.folder)], refused)


def check_chain_in_python(request: ChainRequest) -> CheckResult:
    """Verify a chain folder with the built-in verifier.

    Raises:
        EvidenceError: No key was given, or a file cannot be read.
    """
    from agent_forge.evidence.chain import verify_chain
    from agent_forge.evidence.keys import load_public_key

    if not request.keys:
        msg = "A chain needs at least one --key."
        raise EvidenceError(msg)
    try:
        files = {
            path.name: path.read_bytes()
            for path in sorted(request.folder.iterdir())
            if path.is_file()
        }
        keys = [load_public_key(path.read_bytes()) for path in request.keys]
        approvers = [load_public_key(path.read_bytes()) for path in request.approver_keys]
    except OSError as exc:
        msg = f"Cannot read {exc.filename}: {exc.strerror}"
        raise EvidenceError(msg) from exc
    outcome = verify_chain(
        files, keys, approver_keys=approvers, require_approval=request.require_approval
    )
    code = EXIT_VERIFIED if outcome.verified else EXIT_NOT_VERIFIED
    return CheckResult(outcome.to_dict(), code, "python")


def check_chain(request: ChainRequest, *, prefer_binary: bool = True) -> CheckResult:
    """Verify a chain with ``forge-verify`` when it is installed and wanted, else in Python."""
    binary = find_verifier() if prefer_binary else None
    if binary is not None:
        return check_chain_with_binary(binary, request)
    return check_chain_in_python(request)
