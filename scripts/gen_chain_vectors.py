#!/usr/bin/env python3
"""Regenerate the evidence-chain test vectors in ``tests/fixtures/evidence/chains/`` (#851).

The Python verifier and the Go verifier (``forge-verify``) both read
``chain_vectors.json``: each case names a chain folder, the trusted keys, the
options, and the reason and link the verifier must return.

Every key here is Ed25519 and derived from a fixed seed, and the approval time
is fixed, so the output is the same on every run and no private key is
committed. ``tests/unit/test_evidence_chain.py`` regenerates and compares.

Usage::

    python scripts/gen_chain_vectors.py
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from gen_evidence_vectors import _report, seeded_key  # noqa: E402

from agent_forge.agent.frozen_spec import _split_sections, spec_digest  # noqa: E402
from agent_forge.evidence import dsse  # noqa: E402
from agent_forge.evidence.chain import (  # noqa: E402
    CHAIN_FILE,
    RUN_FILE,
    SPEC_FILE,
    ChainInputs,
    build_approval,
    build_chain,
)
from agent_forge.evidence.signing import sign_report  # noqa: E402
from agent_forge.evidence.statement import sha256_hex, statement_bytes  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.evidence.keys import PrivateKey

OUT = ROOT / "tests" / "fixtures" / "evidence"
NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
APPROVAL_FILE = "approval-1.intoto.jsonl"
RECORD_FILE = "record-1-release-1.2.md"

SPEC_BODY = """
## Goal
`/health` answers 200 when the service is up.

## Non-goals
No new dependency.

## Acceptance checks
| # | What must be true | Command |
| --- | --- | --- |
| 1 | The health test passes | `python -m pytest -q tests/test_health.py` |
| 2 | The page reads well | By hand: the owner reads the status page |

## Check files
None: the test is written by the change.

## Notes
Not frozen: this section may change after approval.
"""
RECORD = (
    b"---\nrecord: release\ntitle: Release 1.2\nstatus: decided\n---\n"
    b"## Plan\nShip the health fix.\n"
)


def chain_keys() -> dict[str, PrivateKey]:
    """Return the named test keys; all Ed25519, so signatures are deterministic."""
    return {
        "ed25519": seeded_key("ed25519", "ed25519"),
        "approver": seeded_key("ed25519", "approver"),
        "stranger": seeded_key("ed25519", "stranger"),
    }


def spec_file(body: str = SPEC_BODY) -> bytes:
    """Return an approved spec whose header records the digest of *body*'s frozen sections."""
    digest = spec_digest(_split_sections(body))
    header = (
        f"---\nrecord: spec\ntitle: Health check\nstatus: decided\nfrozen_sha256: {digest}\n---"
    )
    return (header + body).encode()


def _digest(spec: bytes) -> str:
    return spec_digest(_split_sections(spec.decode().split("---\n", 2)[2]))


def _line(envelope: dsse.Envelope) -> bytes:
    return (envelope.to_json() + "\n").encode()


def _run(signer: PrivateKey, spec: bytes | None, run_id: str = "run-0001") -> bytes:
    extra = {"spec": {"title": "Health check", "digest": _digest(spec)}} if spec else {}
    report = _report(**extra)
    report["run_id"] = run_id
    return _line(sign_report(report, signer))


def _resign(
    files: dict[str, bytes], signer: PrivateKey, edit: Callable[[dict[str, Any]], None]
) -> dict[str, bytes]:
    envelope = dsse.Envelope.from_json(files[CHAIN_FILE].decode().strip())
    statement = json.loads(envelope.payload)
    edit(statement)
    return {**files, CHAIN_FILE: _line(dsse.sign(statement_bytes(statement), signer))}


def build_cases(k: dict[str, PrivateKey]) -> list[dict[str, Any]]:  # noqa: C901 - a flat list of cases
    """Return every case with its folder's files."""
    signer, approver = k["ed25519"], k["approver"]
    spec = spec_file()
    run = _run(signer, spec)
    approval = _line(build_approval(run, approver, approver="Dana", now=NOW))
    records = (("release-1.2.md", RECORD),)
    full = build_chain(ChainInputs(run, spec, (approval,), records), signer)
    bare_run = _run(signer, None)
    cases: list[dict[str, Any]] = []

    def add(
        name: str,
        files: dict[str, bytes],
        reason: str,
        link: str = "",
        *,
        keys: tuple[str, ...] = ("ed25519",),
        approvers: tuple[str, ...] = ("approver",),
        require_approval: bool = False,
        description: str,
    ) -> None:
        cases.append(
            {
                "name": name,
                "description": description,
                "files": files,
                "keys": list(keys),
                "approver_keys": list(approvers),
                "require_approval": require_approval,
                "expected_reason": reason,
                "expected_link": link,
            }
        )

    def without(name: str) -> dict[str, bytes]:
        return {key: value for key, value in full.items() if key != name}

    def changed(name: str) -> dict[str, bytes]:
        return {**full, name: full[name] + b"\n"}

    add(
        "complete",
        full,
        "verified",
        require_approval=True,
        description="A run, its spec, one approval and one record.",
    )
    add(
        "run-only",
        build_chain(ChainInputs(bare_run), signer),
        "verified",
        description="A run without a spec, approvals or records.",
    )
    add("no-chain-file", without(CHAIN_FILE), "link_missing", "chain", description="No chain file.")
    add(
        "chain-wrong-key",
        full,
        "chain_invalid",
        "chain",
        keys=("stranger",),
        description="The chain is signed by a key the verifier does not trust.",
    )
    add(
        "chain-is-a-run-report",
        {**full, CHAIN_FILE: run},
        "chain_invalid",
        "chain",
        description="The chain file holds a signed run report, not a chain.",
    )

    def second_run(statement: dict[str, Any]) -> None:
        links = statement["predicate"]["links"]
        links.append(next(link for link in links if link["kind"] == "run"))

    add(
        "two-runs",
        _resign(full, signer, second_run),
        "chain_invalid",
        "chain",
        description="A chain lists two runs.",
    )
    for file_name, link in (
        (RUN_FILE, "run"),
        (SPEC_FILE, "spec"),
        (APPROVAL_FILE, "approval:1"),
        (RECORD_FILE, "record:1"),
    ):
        slug = link.replace(":1", "")
        add(
            f"{slug}-changed",
            changed(file_name),
            "link_changed",
            link,
            description=f"The {slug} file was edited after the chain was signed.",
        )
        add(
            f"{slug}-missing",
            without(file_name),
            "link_missing",
            link,
            description=f"The {slug} file is not in the folder.",
        )
    add(
        "run-untrusted-key",
        build_chain(ChainInputs(_run(k["stranger"], None)), signer),
        "link_invalid",
        "run",
        description="The run report is signed by a key the verifier does not trust.",
    )

    def other_subject(statement: dict[str, Any]) -> None:
        statement["subject"][0]["digest"]["sha256"] = "0" * 64

    add(
        "run-subjects-differ",
        _resign(full, signer, other_subject),
        "link_mismatch",
        "run",
        description="The chain's subjects are not the run's subjects.",
    )

    def other_spec_digest(statement: dict[str, Any]) -> None:
        link = next(item for item in statement["predicate"]["links"] if item["kind"] == "run")
        link["spec_digest"] = "1" * 64

    add(
        "run-spec-digest-differs",
        _resign(full, signer, other_spec_digest),
        "link_mismatch",
        "run",
        description="The chain records another spec digest for the run than its report holds.",
    )
    other = spec_file(SPEC_BODY.replace("200", "204"))

    def swap_spec(statement: dict[str, Any]) -> None:
        link = next(item for item in statement["predicate"]["links"] if item["kind"] == "spec")
        link["sha256"], link["frozen_sha256"] = sha256_hex(other), _digest(other)

    add(
        "spec-swapped",
        {**_resign(full, signer, swap_spec), SPEC_FILE: other},
        "link_mismatch",
        "spec",
        description="Another approved spec, re-signed into the chain; the run did not use it.",
    )
    edited = spec.replace(b"answers 200", b"answers 500")

    def edited_spec(statement: dict[str, Any]) -> None:
        link = next(item for item in statement["predicate"]["links"] if item["kind"] == "spec")
        link["sha256"] = sha256_hex(edited)

    add(
        "spec-edited-and-resigned",
        {**_resign(full, signer, edited_spec), SPEC_FILE: edited},
        "link_mismatch",
        "spec",
        description="The spec's goal was edited and the chain re-signed; its digest gives it away.",
    )

    def drop_spec(statement: dict[str, Any]) -> None:
        links = statement["predicate"]["links"]
        statement["predicate"]["links"] = [link for link in links if link["kind"] != "spec"]

    add(
        "spec-link-dropped",
        _resign(full, signer, drop_spec),
        "link_missing",
        "spec",
        description="The run used a spec, and the chain no longer lists it.",
    )
    add(
        "approver-untrusted",
        full,
        "link_invalid",
        "approval:1",
        approvers=("stranger",),
        description="The approval is signed by a key the verifier does not trust as an approver.",
    )
    add(
        "no-approver-keys",
        full,
        "link_invalid",
        "approval:1",
        approvers=(),
        description="The chain holds an approval and the verifier trusts no approver.",
    )
    elsewhere = _line(
        build_approval(_run(signer, None, "run-0002"), approver, approver="Dana", now=NOW)
    )
    add(
        "approval-of-another-run",
        build_chain(ChainInputs(bare_run, approvals=(elsewhere,)), signer),
        "link_mismatch",
        "approval:1",
        description="A valid approval, of another run.",
    )
    not_approval = _line(dsse.sign(dsse.Envelope.from_json(run.decode().strip()).payload, approver))

    def swap_approval(statement: dict[str, Any]) -> None:
        link = next(item for item in statement["predicate"]["links"] if item["kind"] == "approval")
        link["sha256"] = sha256_hex(not_approval)

    add(
        "approval-is-a-run-report",
        {**_resign(full, signer, swap_approval), APPROVAL_FILE: not_approval},
        "link_invalid",
        "approval:1",
        description="An approver signed a run report, not an approval.",
    )
    rejection = _line(
        build_approval(bare_run, approver, approver="Dana", decision="rejected", now=NOW)
    )
    rejected = build_chain(ChainInputs(bare_run, approvals=(rejection,)), signer)
    add("rejected", rejected, "verified", description="A chain that records a rejection.")
    add(
        "rejected-approval-required",
        rejected,
        "approval_missing",
        "approval",
        require_approval=True,
        description="An approval is required and the only decision is a rejection.",
    )
    add(
        "no-approval-required",
        build_chain(ChainInputs(bare_run), signer),
        "approval_missing",
        "approval",
        require_approval=True,
        description="An approval is required and the chain has none.",
    )
    return cases


def write(out: Path) -> int:
    """Write the keys, chain folders and ``chain_vectors.json`` under *out*."""
    k = chain_keys()
    (out / "keys").mkdir(parents=True, exist_ok=True)
    for name, key in k.items():
        (out / "keys" / f"{name}.pub").write_bytes(key.public_key().to_pem())
    chains = out / "chains"
    if chains.exists():
        shutil.rmtree(chains)
    vectors = []
    for case in build_cases(k):
        folder = chains / case["name"]
        folder.mkdir(parents=True)
        for name, content in case.pop("files").items():
            (folder / name).write_bytes(content)
        vectors.append(
            {
                **case,
                "folder": f"chains/{case['name']}",
                "keys": [f"keys/{name}.pub" for name in case["keys"]],
                "approver_keys": [f"keys/{name}.pub" for name in case["approver_keys"]],
            }
        )
    document = {"schema_version": "agent-forge-chain-vectors-v1", "cases": vectors}
    (out / "chain_vectors.json").write_text(json.dumps(document, indent=2) + "\n")
    return len(vectors)


if __name__ == "__main__":
    print(f"Wrote {write(OUT)} cases to {OUT.relative_to(ROOT)}")
