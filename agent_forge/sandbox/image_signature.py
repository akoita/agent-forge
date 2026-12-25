"""Check that a pulled sandbox image was signed by agent-forge's own CI.

CI signs each published bundled image with Sigstore keyless signing: the
signature is tied to the GitHub Actions identity of the ``sandbox-images``
workflow on ``main``, recorded in the public Rekor transparency log, and needs
no long-lived key (https://docs.sigstore.dev/cosign/signing/overview/). Studio
verifies a pulled image with ``cosign verify`` against that identity before it
uses it. An image that fails the check is never used: Studio builds the image
locally from the Dockerfile it ships, which needs no trust in the registry.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from typing import Literal

from agent_forge.host_programs import find_program

SignaturePolicy = Literal["auto", "require", "off"]

#: The OIDC issuer of GitHub Actions tokens.
GITHUB_ACTIONS_ISSUER = "https://token.actions.githubusercontent.com"
_WORKFLOW = ".github/workflows/sandbox-images.yml"
_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_DIGEST_REF = re.compile(r"^[a-z0-9.\-/:]+@sha256:[0-9a-f]{64}$")
_VERIFY_TIMEOUT_SECONDS = 120


@dataclass(frozen=True)
class SignatureCheck:
    """Whether a pulled image may be used, and why."""

    accepted: bool
    detail: str


def signer_identity(owner: str) -> str:
    """The certificate identity CI signs with, as an anchored regular expression.

    Only dots are escaped: cosign uses Go's RE2 syntax, and *owner* is already
    limited to letters, digits and hyphens by :func:`registry_owner`.
    """
    path = f"github.com/{owner}/agent-forge/{_WORKFLOW}".replace(".", "\\.")
    return f"^https://{path}@refs/heads/main$"


def registry_owner(registry: str) -> str | None:
    """The GitHub owner of a ``ghcr.io/<owner>`` registry, or ``None`` for others."""
    host, _, owner = registry.strip().rstrip("/").partition("/")
    if host != "ghcr.io" or not _OWNER.match(owner):
        return None
    return owner


def check_image_signature(image_ref: str, registry: str, policy: SignaturePolicy) -> SignatureCheck:
    """Decide whether the pulled image *image_ref* (``repo@sha256:...``) may be used.

    Args:
        image_ref: The pulled image by digest, so the checked image is the one used.
        registry: The registry namespace it came from, such as ``ghcr.io/akoita``.
        policy: ``require`` uses only verified images; ``auto`` verifies when
            ``cosign`` is installed and otherwise accepts the image (the label
            check still applies); ``off`` skips the check.

    Returns:
        The decision and a line for the build log.
    """
    if policy == "off":
        return SignatureCheck(True, "Signature check is off (sandbox.image_signature).")
    cosign = find_program("cosign")
    if cosign is None:
        if policy == "require":
            return SignatureCheck(False, "cosign is not installed, so the signature is unchecked.")
        return SignatureCheck(True, "cosign is not installed; signature not checked.")
    owner = registry_owner(registry)
    if owner is None:
        return SignatureCheck(
            policy != "require", f"No known signer for {registry}; signature not checked."
        )
    if not _DIGEST_REF.match(image_ref):
        return SignatureCheck(False, "The pulled image has no registry digest to verify.")
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [
                cosign,
                "verify",
                "--certificate-identity-regexp",
                signer_identity(owner),
                "--certificate-oidc-issuer",
                GITHUB_ACTIONS_ISSUER,
                image_ref,
            ],
            capture_output=True,
            text=True,
            timeout=_VERIFY_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return SignatureCheck(False, f"cosign verify could not run ({exc}).")
    if result.returncode != 0:
        reason = (result.stderr or result.stdout).strip().splitlines()
        return SignatureCheck(
            False, f"Signature check failed: {reason[-1] if reason else 'no detail'}"
        )
    return SignatureCheck(True, "Signature verified: signed by agent-forge CI.")
