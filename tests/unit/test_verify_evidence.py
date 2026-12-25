"""``agent-forge verify-evidence``, the Python verifier and ``forge-verify`` agree (#852)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

pytest.importorskip("cryptography")

from agent_forge.cli import main
from agent_forge.evidence.check import (
    VERIFIER_ENV,
    ChainRequest,
    CheckRequest,
    check_chain_in_python,
    check_chain_with_binary,
    check_evidence,
    check_in_python,
    check_with_binary,
)
from agent_forge.evidence.statement import EvidenceError

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "tests" / "fixtures" / "evidence"
CASES: list[dict[str, Any]] = json.loads((VECTORS / "vectors.json").read_text())["cases"]


def _request(case: dict[str, Any]) -> CheckRequest:
    return CheckRequest(
        path=VECTORS / case["envelope"],
        keys=[VECTORS / k for k in case["keys"]],
        subject_files=[VECTORS / f for f in case["subject_files"]],
        require_passed=case["require_passed"],
    )


@pytest.fixture(scope="module")
def forge_verify(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Build forge-verify from tools/forge-verify; skip when Go is not installed."""
    go = shutil.which("go")
    if go is None:
        pytest.skip("Go is not installed")
    out = tmp_path_factory.mktemp("bin") / "forge-verify"
    built = subprocess.run(  # noqa: S603 - fixed arguments
        [go, "build", "-o", str(out), "."],
        cwd=ROOT / "tools" / "forge-verify",
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    if built.returncode != 0:
        pytest.skip(f"forge-verify did not build: {built.stderr[-500:]}")
    return str(out)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_python_and_go_verifiers_agree(case: dict[str, Any], forge_verify: str) -> None:
    python = check_in_python(_request(case))
    go = check_with_binary(forge_verify, _request(case))
    assert python.result["reason"] == case["expected_reason"]
    assert go.result["reason"] == case["expected_reason"]
    assert go.exit_code == python.exit_code
    for key in ("verified", "run_id", "run_state", "check_reason", "schema_version"):
        assert go.result[key] == python.result[key], key
    assert sorted(go.result["keyids"]) == sorted(python.result["keyids"])
    assert go.result["subjects"] == python.result["subjects"]


CHAIN_CASES: list[dict[str, Any]] = json.loads((VECTORS / "chain_vectors.json").read_text())[
    "cases"
]


@pytest.mark.parametrize("case", CHAIN_CASES, ids=lambda c: c["name"])
def test_python_and_go_chain_verifiers_agree(case: dict[str, Any], forge_verify: str) -> None:
    request = ChainRequest(
        folder=VECTORS / case["folder"],
        keys=[VECTORS / key for key in case["keys"]],
        approver_keys=[VECTORS / key for key in case["approver_keys"]],
        require_approval=case["require_approval"],
    )
    python = check_chain_in_python(request)
    go = check_chain_with_binary(forge_verify, request)
    assert go.exit_code == python.exit_code
    assert (go.result["reason"], go.result["link"]) == (
        case["expected_reason"],
        case["expected_link"],
    )
    for key in ("verified", "reason", "link", "schema_version", "subjects"):
        assert go.result[key] == python.result[key], key
    assert sorted(go.result["keyids"]) == sorted(python.result["keyids"])
    assert [(x["name"], x["kind"]) for x in go.result["links"]] == [
        (x["name"], x["kind"]) for x in python.result["links"]
    ]


def test_chain_cli_uses_the_binary_when_configured(
    forge_verify: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(VERIFIER_ENV, forge_verify)
    args = [
        "evidence",
        "verify-chain",
        str(VECTORS / "chains" / "complete"),
        "--key",
        str(VECTORS / "keys" / "ed25519.pub"),
        "--approver-key",
        str(VECTORS / "keys" / "approver.pub"),
    ]
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 0, result.output
    assert "(verifier: forge-verify)" in result.output
    result = CliRunner().invoke(main, [*args, "--builtin"])
    assert "(verifier: python)" in result.output


def test_binary_is_used_when_configured(forge_verify: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(VERIFIER_ENV, forge_verify)
    checked = check_evidence(_request(CASES[0]))
    assert checked.verifier == "forge-verify"
    assert checked.result["verified"] is True


def test_python_fallback_when_no_binary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(VERIFIER_ENV, str(tmp_path / "missing"))
    checked = check_evidence(_request(CASES[0]))
    assert checked.verifier == "python"
    assert checked.exit_code == 0


def test_python_refuses_a_keyless_bundle(tmp_path: Path) -> None:
    bundle = tmp_path / "run.json.sigstore.json"
    bundle.write_text('{"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json"}')
    with pytest.raises(EvidenceError, match="forge-verify"):
        check_in_python(CheckRequest(path=bundle, keys=[VECTORS / "keys" / "ecdsa.pub"]))


def test_binary_usage_error_is_raised(forge_verify: str) -> None:
    with pytest.raises(EvidenceError, match="--key"):
        check_with_binary(forge_verify, CheckRequest(path=VECTORS / CASES[0]["envelope"]))


@pytest.mark.parametrize(
    ("args", "code", "text"),
    [
        (["--key", "keys/ecdsa.pub", "envelopes/patch-ecdsa.intoto.jsonl"], 0, "VERIFIED"),
        (
            ["--key", "keys/ecdsa.pub", "--require-passed", "envelopes/failed-run.intoto.jsonl"],
            1,
            "check_not_passed",
        ),
        (["envelopes/patch-ecdsa.intoto.jsonl"], 2, "needs at least one --key"),
    ],
)
def test_cli(
    args: list[str], code: int, text: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(VERIFIER_ENV, str(tmp_path / "missing"))
    full = [str(VECTORS / a) if "/" in a else a for a in args]
    result = CliRunner().invoke(main, ["verify-evidence", *full])
    assert result.exit_code == code, result.output
    assert text in result.output


def test_cli_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(VERIFIER_ENV, str(tmp_path / "missing"))
    result = CliRunner().invoke(
        main,
        [
            "verify-evidence",
            "--format",
            "json",
            "--key",
            str(VECTORS / "keys" / "ed25519.pub"),
            str(VECTORS / "envelopes" / "patch-ed25519.intoto.jsonl"),
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["schema_version"] == "agent-forge-evidence-verification-v1"
