"""``agent-forge evidence`` and signing after ``agent-forge run --report-file`` (#850)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

pytest.importorskip("cryptography")

from agent_forge.cli import main
from agent_forge.cli.run_support import _sign_report_file
from agent_forge.config import EvidenceSettings
from agent_forge.evidence.keys import load_public_key
from agent_forge.evidence.verify import verify_envelope

VECTORS = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "evidence"


def _report() -> dict[str, object]:
    return json.loads((VECTORS / "reports" / "patch-run.json").read_text())


def test_keygen_then_sign(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_FORGE_EVIDENCE_KEY_PASSWORD", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    runner = CliRunner()
    result = runner.invoke(main, ["evidence", "keygen", str(tmp_path / "forge")])
    assert result.exit_code == 0, result.output
    private = tmp_path / "forge.key"
    assert private.stat().st_mode & 0o777 == 0o600
    report = tmp_path / "run.json"
    report.write_text(json.dumps(_report()))
    result = runner.invoke(main, ["evidence", "sign", str(report), "--key", str(private)])
    assert result.exit_code == 0, result.output
    envelope = tmp_path / "run.json.intoto.jsonl"
    public = load_public_key((tmp_path / "forge.pub").read_bytes())
    assert verify_envelope(envelope.read_text(), [public]).verified


def test_keygen_refuses_to_overwrite(tmp_path: Path) -> None:
    (tmp_path / "forge.key").write_text("x")
    result = CliRunner().invoke(main, ["evidence", "keygen", str(tmp_path / "forge")])
    assert result.exit_code != 0
    assert "exists" in result.output


def test_sign_unverified_report_fails(tmp_path: Path) -> None:
    runner = CliRunner()
    runner.invoke(main, ["evidence", "keygen", str(tmp_path / "forge")])
    report = _report()
    report.pop("verification")
    path = tmp_path / "run.json"
    path.write_text(json.dumps(report))
    result = runner.invoke(
        main, ["evidence", "sign", str(path), "--key", str(tmp_path / "forge.key")]
    )
    assert result.exit_code == 1
    assert "Only a verified run" in result.output


def test_run_report_is_signed_when_configured(tmp_path: Path) -> None:
    runner = CliRunner()
    runner.invoke(main, ["evidence", "keygen", str(tmp_path / "forge")])
    report_path = tmp_path / "out" / "run.json"
    report_path.parent.mkdir()
    payload = _report()
    report_path.write_text(json.dumps(payload))
    settings = EvidenceSettings(signing="key", signing_key=str(tmp_path / "forge.key"))
    assert _sign_report_file(payload, report_path, settings) is None
    envelope = report_path.with_name("run.json.intoto.jsonl")
    public = load_public_key((tmp_path / "forge.pub").read_bytes())
    assert verify_envelope(envelope.read_text(), [public]).verified


def test_run_without_verification_stays_unsigned(tmp_path: Path) -> None:
    payload = _report()
    payload.pop("verification")
    report_path = tmp_path / "run.json"
    settings = SimpleNamespace(signing="key", signing_key="missing.key")
    assert _sign_report_file(payload, report_path, settings) is None
    assert not report_path.with_name("run.json.intoto.jsonl").exists()


def test_signing_failure_is_returned(tmp_path: Path) -> None:
    settings = EvidenceSettings(signing="key", signing_key=str(tmp_path / "missing.key"))
    error = _sign_report_file(_report(), tmp_path / "run.json", settings)
    assert error is not None
    assert "Cannot read the signing key" in error


def test_signing_off_does_nothing(tmp_path: Path) -> None:
    assert _sign_report_file(_report(), tmp_path / "run.json", EvidenceSettings()) is None
    assert _sign_report_file(_report(), tmp_path / "run.json", None) is None


@pytest.mark.parametrize("kind", ["patch", "artifacts"])
def test_real_run_payload_signs_and_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    import base64

    from agent_forge.agent.models import AgentConfig, AgentRun
    from agent_forge.agent.verification import VerificationResult
    from agent_forge.cli.run_support import _run_output_payload
    from agent_forge.evidence.keys import generate_private_key
    from agent_forge.evidence.signing import sign_report

    monkeypatch.setattr("agent_forge.cli.run_support.USER_CONFIG_DIR", tmp_path)
    run = AgentRun(task="t", repo_path=str(tmp_path), config=AgentConfig())
    run.verification = VerificationResult(
        base_revision="a" * 40,
        patch="diff\r\n" if kind == "patch" else "",
        reason="verified",
        command="check",
        kind=kind,
        artifacts={"out/a.json": base64.b64encode(b"{}").decode()} if kind == "artifacts" else {},
    )
    payload = json.loads(json.dumps(_run_output_payload(run)))
    key = generate_private_key()
    envelope = sign_report(payload, key)
    outcome = verify_envelope(envelope.to_json(), [key.public_key()], require_passed=True)
    assert outcome.verified, outcome.detail
