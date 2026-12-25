"""The evidence chain: spec, run, approvals and records linked and signed (#851)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from agent_forge.agent.frozen_spec import _split_header, _split_sections, spec_digest
from agent_forge.cli.evidence import evidence_group
from agent_forge.evidence import dsse
from agent_forge.evidence.chain import (
    CHAIN_FILE,
    RUN_FILE,
    SPEC_FILE,
    ChainInputs,
    ChainOutcome,
    ChainReason,
    build_approval,
    build_chain,
    verify_chain,
)
from agent_forge.evidence.check import VERIFIER_ENV, ChainRequest, check_chain_in_python
from agent_forge.evidence.keys import PrivateKey, generate_private_key, private_key_pem
from agent_forge.evidence.signing import sign_report
from agent_forge.evidence.statement import EvidenceError, statement_bytes

PATCH = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-a\n+b\n"
SPEC_BODY = """
## Goal
Round half up.

## Non-goals
No new dependency.

## Acceptance checks
| # | What must be true | Command |
| --- | --- | --- |
| 1 | Rounding passes | `python -m pytest -q tests/test_round.py` |

## Check files
None: the test is new.
"""
RECORD = b"---\nrecord: release\ntitle: Release 1.2\nstatus: decided\n---\n## Plan\nShip it.\n"
APPROVER_FILE = "approval-1.intoto.jsonl"


def _spec(body: str = SPEC_BODY, *, digest: str | None = None) -> bytes:
    found = spec_digest(_split_sections(body))
    frozen = digest or found
    header = f"---\nrecord: spec\ntitle: Rounding\nstatus: decided\nfrozen_sha256: {frozen}\n---"
    return (header + body).encode()


def _digest(spec: bytes) -> str:
    return _split_header(spec.decode())[0]["frozen_sha256"]


def _report(spec_digest_value: str = "") -> dict[str, Any]:
    verification: dict[str, Any] = {"kind": "patch", "patch": PATCH, "reason": "verified"}
    if spec_digest_value:
        verification["spec"] = {"title": "Rounding", "digest": spec_digest_value}
    return {
        "schema_version": "agent-forge-run-result-v1",
        "run_id": "run-1",
        "state": "completed",
        "verification": verification,
    }


@pytest.fixture(scope="module")
def signer() -> PrivateKey:
    return generate_private_key("ed25519")


@pytest.fixture(scope="module")
def approver() -> PrivateKey:
    return generate_private_key("ecdsa-p256")


def _run(signer: PrivateKey, spec: bytes | None) -> bytes:
    report = _report(_digest(spec) if spec else "")
    return (sign_report(report, signer).to_json() + "\n").encode()


@pytest.fixture
def chain(signer: PrivateKey, approver: PrivateKey) -> dict[str, bytes]:
    spec = _spec()
    run = _run(signer, spec)
    approval = build_approval(
        run, approver, approver="Dana", now=datetime(2026, 12, 25, tzinfo=UTC)
    )
    inputs = ChainInputs(
        run_envelope=run,
        spec=spec,
        approvals=((approval.to_json() + "\n").encode(),),
        records=(("release 1.2.md", RECORD),),
    )
    return build_chain(inputs, signer)


def _verify(
    files: dict[str, bytes], signer: PrivateKey, approver: PrivateKey, **kwargs: Any
) -> ChainOutcome:
    return verify_chain(
        files, [signer.public_key()], approver_keys=[approver.public_key()], **kwargs
    )


def test_chain_verifies_and_lists_every_link(
    chain: dict[str, bytes], signer: PrivateKey, approver: PrivateKey
) -> None:
    outcome = _verify(chain, signer, approver, require_approval=True)
    assert outcome.verified, outcome.detail
    assert [link["name"] for link in outcome.links] == ["run", "spec", "approval:1", "record:1"]
    assert "Dana approved" in outcome.links[2]["detail"]
    assert outcome.subjects[0]["name"] == "change.patch"
    assert outcome.to_dict()["schema_version"] == "agent-forge-chain-verification-v1"
    assert "record-1-release_1.2.md" in chain


@pytest.mark.parametrize(
    ("file_name", "link"),
    [
        (SPEC_FILE, "spec"),
        (RUN_FILE, "run"),
        (APPROVER_FILE, "approval:1"),
        ("record-1-release_1.2.md", "record:1"),
    ],
)
def test_tampering_with_a_link_names_it(
    chain: dict[str, bytes], signer: PrivateKey, approver: PrivateKey, file_name: str, link: str
) -> None:
    changed = dict(chain)
    changed[file_name] += b" "
    outcome = _verify(changed, signer, approver)
    assert (outcome.reason, outcome.link) == (ChainReason.LINK_CHANGED, link)
    missing = {name: data for name, data in chain.items() if name != file_name}
    outcome = _verify(missing, signer, approver)
    assert (outcome.reason, outcome.link) == (ChainReason.LINK_MISSING, link)


def test_tampering_with_the_chain_file_is_named(
    chain: dict[str, bytes], signer: PrivateKey, approver: PrivateKey
) -> None:
    envelope = json.loads(chain[CHAIN_FILE])
    envelope["payload"] = envelope["payload"][:-4] + "AAAA"
    changed = {**chain, CHAIN_FILE: json.dumps(envelope).encode()}
    outcome = _verify(changed, signer, approver)
    assert (outcome.reason, outcome.link) == (ChainReason.CHAIN_INVALID, "chain")
    outcome = _verify(chain, approver, approver)  # the wrong key for the chain
    assert (outcome.reason, outcome.link) == (ChainReason.CHAIN_INVALID, "chain")


def _resign(chain: dict[str, bytes], signer: PrivateKey, edit: Any) -> dict[str, bytes]:
    """Return *chain* with its statement changed by *edit* and signed again."""
    envelope = dsse.Envelope.from_json(chain[CHAIN_FILE].decode().strip())
    statement = json.loads(envelope.payload)
    edit(statement)
    signed = dsse.sign(statement_bytes(statement), signer)
    return {**chain, CHAIN_FILE: (signed.to_json() + "\n").encode()}


def test_an_untrusted_approver_is_refused(
    chain: dict[str, bytes], signer: PrivateKey, approver: PrivateKey
) -> None:
    outcome = verify_chain(chain, [signer.public_key()], approver_keys=[signer.public_key()])
    assert (outcome.reason, outcome.link) == (ChainReason.LINK_INVALID, "approval:1")
    outcome = verify_chain(chain, [signer.public_key()])
    assert (outcome.reason, outcome.link) == (ChainReason.LINK_INVALID, "approval:1")


def test_an_approval_of_another_run_is_refused(signer: PrivateKey, approver: PrivateKey) -> None:
    run = _run(signer, None)
    other = (sign_report({**_report(), "run_id": "run-2"}, signer).to_json() + "\n").encode()
    approval = (build_approval(other, approver, approver="Dana").to_json() + "\n").encode()
    files = build_chain(ChainInputs(run_envelope=run, approvals=(approval,)), signer)
    outcome = _verify(files, signer, approver)
    assert (outcome.reason, outcome.link) == (ChainReason.LINK_MISMATCH, "approval:1")


def test_a_rejection_does_not_count_as_approval(signer: PrivateKey, approver: PrivateKey) -> None:
    run = _run(signer, None)
    rejection = build_approval(run, approver, approver="Dana", decision="rejected")
    files = build_chain(
        ChainInputs(run_envelope=run, approvals=((rejection.to_json() + "\n").encode(),)), signer
    )
    assert _verify(files, signer, approver).verified
    outcome = _verify(files, signer, approver, require_approval=True)
    assert (outcome.reason, outcome.link) == (ChainReason.APPROVAL_MISSING, "approval")


def test_a_run_signed_by_an_unknown_key_breaks_the_run_link(
    signer: PrivateKey, approver: PrivateKey
) -> None:
    files = build_chain(ChainInputs(run_envelope=_run(approver, None)), signer)
    outcome = _verify(files, signer, approver)
    assert (outcome.reason, outcome.link) == (ChainReason.LINK_INVALID, "run")
    assert "no_valid_signature" in outcome.detail


def test_dropping_the_spec_link_is_noticed(
    chain: dict[str, bytes], signer: PrivateKey, approver: PrivateKey
) -> None:
    def drop(statement: dict[str, Any]) -> None:
        links = statement["predicate"]["links"]
        statement["predicate"]["links"] = [link for link in links if link["kind"] != "spec"]

    outcome = _verify(_resign(chain, signer, drop), signer, approver)
    assert (outcome.reason, outcome.link) == (ChainReason.LINK_MISSING, "spec")


def test_swapping_in_another_frozen_spec_is_noticed(
    chain: dict[str, bytes], signer: PrivateKey, approver: PrivateKey
) -> None:
    other = _spec(SPEC_BODY.replace("half up", "half down"))

    def swap(statement: dict[str, Any]) -> None:
        from agent_forge.evidence.statement import sha256_hex

        link = next(item for item in statement["predicate"]["links"] if item["kind"] == "spec")
        link["sha256"], link["frozen_sha256"] = sha256_hex(other), _digest(other)

    changed = {**_resign(chain, signer, swap), SPEC_FILE: other}
    outcome = _verify(changed, signer, approver)
    assert (outcome.reason, outcome.link) == (ChainReason.LINK_MISMATCH, "spec")


def test_building_refuses_a_spec_that_is_not_the_runs(signer: PrivateKey) -> None:
    spec = _spec()
    other = _spec(SPEC_BODY.replace("half up", "half down"))
    with pytest.raises(EvidenceError, match="not the one the run was checked against"):
        build_chain(ChainInputs(run_envelope=_run(signer, spec), spec=other), signer)
    with pytest.raises(EvidenceError, match="Add it with --spec"):
        build_chain(ChainInputs(run_envelope=_run(signer, spec)), signer)
    edited = _spec(SPEC_BODY.replace("half up", "half down"), digest=_digest(spec))
    with pytest.raises(EvidenceError, match="not the one the run was checked against"):
        build_chain(ChainInputs(run_envelope=_run(signer, spec), spec=edited), signer)


def test_approval_needs_a_name_and_a_known_decision(signer: PrivateKey) -> None:
    run = _run(signer, None)
    with pytest.raises(EvidenceError, match="approver's name"):
        build_approval(run, signer, approver=" ")
    with pytest.raises(EvidenceError, match="approved, rejected"):
        build_approval(run, signer, approver="Dana", decision="maybe")
    with pytest.raises(EvidenceError):
        build_approval(b"not an envelope", signer, approver="Dana")


def test_cli_approve_chain_and_verify(
    tmp_path: Path, signer: PrivateKey, approver: PrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(VERIFIER_ENV, str(tmp_path / "missing"))
    for name, key in (("signer", signer), ("dana", approver)):
        (tmp_path / f"{name}.key").write_bytes(private_key_pem(key))
        (tmp_path / f"{name}.pub").write_bytes(key.public_key().to_pem())
    spec = _spec()
    (tmp_path / "rounding.md").write_bytes(spec)
    (tmp_path / "release.md").write_bytes(RECORD)
    run = tmp_path / "run.json.intoto.jsonl"
    run.write_bytes(_run(signer, spec))
    runner = CliRunner()

    done = runner.invoke(
        evidence_group, ["approve", str(run), "--as", "Dana", "--key", str(tmp_path / "dana.key")]
    )
    assert done.exit_code == 0, done.output
    approval = tmp_path / f"run.json.approval-{approver.keyid[:8]}.intoto.jsonl"
    assert approval.is_file()

    done = runner.invoke(
        evidence_group,
        [
            "chain",
            str(run),
            "--spec",
            str(tmp_path / "rounding.md"),
            "--approval",
            str(approval),
            "--record",
            str(tmp_path / "release.md"),
            "--key",
            str(tmp_path / "signer.key"),
        ],
    )
    assert done.exit_code == 0, done.output
    folder = tmp_path / "run.json.chain"
    assert (folder / CHAIN_FILE).is_file()

    args = [
        "verify-chain",
        str(folder),
        "--key",
        str(tmp_path / "signer.pub"),
        "--approver-key",
        str(tmp_path / "dana.pub"),
        "--require-approval",
    ]
    done = runner.invoke(evidence_group, args)
    assert done.exit_code == 0, done.output
    assert "VERIFIED: 4 links hold. (verifier: python)" in done.output

    (folder / SPEC_FILE).write_bytes(spec + b"\n")
    done = runner.invoke(evidence_group, [*args, "--format", "json"])
    assert done.exit_code == 1
    result = json.loads(done.output)
    assert (result["reason"], result["link"]) == ("link_changed", "spec")

    done = runner.invoke(evidence_group, ["verify-chain", str(folder)])
    assert done.exit_code == 2
    done = runner.invoke(evidence_group, ["chain", str(run), "--key", str(tmp_path / "signer.key")])
    assert done.exit_code == 1  # the run used a spec, and the folder exists


VECTORS = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "evidence"
CHAIN_CASES: list[dict[str, Any]] = json.loads((VECTORS / "chain_vectors.json").read_text())[
    "cases"
]


def _chain_request(case: dict[str, Any]) -> ChainRequest:
    return ChainRequest(
        folder=VECTORS / case["folder"],
        keys=[VECTORS / key for key in case["keys"]],
        approver_keys=[VECTORS / key for key in case["approver_keys"]],
        require_approval=case["require_approval"],
    )


@pytest.mark.parametrize("case", CHAIN_CASES, ids=lambda c: c["name"])
def test_shared_chain_vectors(case: dict[str, Any]) -> None:
    result = check_chain_in_python(_chain_request(case)).result
    assert (result["reason"], result["link"]) == (case["expected_reason"], case["expected_link"])
    assert result["verified"] is (case["expected_reason"] == "verified")


def test_chain_vectors_are_current(tmp_path: Path) -> None:
    """The committed vectors are what ``scripts/gen_chain_vectors.py`` writes."""
    import importlib.util
    import sys

    scripts = VECTORS.parents[2] / "scripts"
    sys.path.insert(0, str(scripts))
    try:
        spec = importlib.util.spec_from_file_location(
            "gen_chain_vectors", scripts / "gen_chain_vectors.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.write(tmp_path)
    finally:
        sys.path.remove(str(scripts))
    assert (tmp_path / "chain_vectors.json").read_bytes() == (
        VECTORS / "chain_vectors.json"
    ).read_bytes()
    written = sorted(
        p.relative_to(tmp_path) for p in (tmp_path / "chains").rglob("*") if p.is_file()
    )
    kept = sorted(p.relative_to(VECTORS) for p in (VECTORS / "chains").rglob("*") if p.is_file())
    assert written == kept
    for rel in written:
        assert (tmp_path / rel).read_bytes() == (VECTORS / rel).read_bytes(), rel
