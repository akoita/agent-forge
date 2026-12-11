"""Pulled sandbox images are used only when CI's signature checks out (#491)."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from agent_forge.sandbox import image_signature
from agent_forge.sandbox.image_signature import (
    GITHUB_ACTIONS_ISSUER,
    check_image_signature,
    registry_owner,
    signer_identity,
)

_REF = f"ghcr.io/akoita/agent-forge-sandbox@sha256:{'b' * 64}"


def _cosign(monkeypatch: pytest.MonkeyPatch, present: bool = True) -> None:
    monkeypatch.setattr(
        image_signature.shutil, "which", lambda _name: "/usr/bin/cosign" if present else None
    )


def test_identity_is_pinned_to_the_main_branch_workflow() -> None:
    identity = signer_identity("akoita")
    assert identity.startswith("^https://github\\.com/akoita/agent-forge/")
    assert identity.endswith("sandbox-images\\.yml@refs/heads/main$")
    assert registry_owner("ghcr.io/akoita/") == "akoita"
    assert registry_owner("docker.io/akoita") is None
    assert registry_owner("ghcr.io/bad owner") is None


def test_off_skips_and_missing_cosign_depends_on_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    _cosign(monkeypatch, present=False)
    assert check_image_signature(_REF, "ghcr.io/akoita", "off").accepted
    assert check_image_signature(_REF, "ghcr.io/akoita", "auto").accepted
    assert not check_image_signature(_REF, "ghcr.io/akoita", "require").accepted


def test_verify_runs_cosign_against_the_ci_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    _cosign(monkeypatch)
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="[]", stderr="")

    monkeypatch.setattr(image_signature.subprocess, "run", run)
    check = check_image_signature(_REF, "ghcr.io/akoita", "require")
    assert check.accepted
    assert calls == [
        [
            "/usr/bin/cosign",
            "verify",
            "--certificate-identity-regexp",
            signer_identity("akoita"),
            "--certificate-oidc-issuer",
            GITHUB_ACTIONS_ISSUER,
            _REF,
        ]
    ]


@pytest.mark.parametrize("policy", ["auto", "require"])
def test_failed_or_unverifiable_signature_is_rejected(
    monkeypatch: pytest.MonkeyPatch, policy: Any
) -> None:
    _cosign(monkeypatch)

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            argv, 1, stdout="", stderr="Error: no matching signatures"
        )

    monkeypatch.setattr(image_signature.subprocess, "run", run)
    check = check_image_signature(_REF, "ghcr.io/akoita", policy)
    assert not check.accepted
    assert "no matching signatures" in check.detail
    assert not check_image_signature("", "ghcr.io/akoita", policy).accepted
