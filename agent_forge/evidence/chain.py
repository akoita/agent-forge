"""Link a change's spec, run, approvals and decision records in one signed chain (#851).

Each artifact is signed or approved alone; the chain proves they belong to the
same change. A chain is a folder: a copy of every link's file, and
``chain.intoto.jsonl``, a DSSE envelope over an in-toto statement whose
subjects are the change (the run's patch and outputs) and whose predicate
lists each link with its SHA-256.

| Link | File | What ties it to the change |
| --- | --- | --- |
| ``run`` | the signed run report | its subjects are the chain's subjects |
| ``spec`` | the approved spec | its frozen digest is the one the run's check used |
| ``approval:<n>`` | an approval a person signed | it names the run's envelope and subjects |
| ``record:<n>`` | a decision record | its digest in the signed chain |

Verification checks the links in that order and stops at the first one that
fails, with a reason code and the link's name.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from agent_forge.evidence import dsse
from agent_forge.evidence.statement import (
    STATEMENT_TYPE,
    EvidenceError,
    sha256_hex,
    statement_bytes,
)
from agent_forge.evidence.verify import VerifyReason, verify_envelope

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.evidence.keys import PublicKey, Signer

_DOCS = "https://github.com/akoita/agent-forge/blob/main/docs/attestations"
CHAIN_PREDICATE_TYPE = f"{_DOCS}/change-chain-v1.md"
APPROVAL_PREDICATE_TYPE = f"{_DOCS}/approval-v1.md"
CHAIN_FILE = "chain.intoto.jsonl"
RUN_FILE = "run.intoto.jsonl"
SPEC_FILE = "spec.md"
RESULT_SCHEMA = "agent-forge-chain-verification-v1"
DECISIONS = ("approved", "rejected")
CHAIN_LINK = "chain"
"""Link name used when the chain's own envelope or statement is at fault."""


class ChainReason(StrEnum):
    """Why chain verification ended where it did."""

    VERIFIED = "verified"
    CHAIN_INVALID = "chain_invalid"
    LINK_MISSING = "link_missing"
    LINK_CHANGED = "link_changed"
    LINK_INVALID = "link_invalid"
    LINK_MISMATCH = "link_mismatch"
    APPROVAL_MISSING = "approval_missing"


@dataclass(frozen=True)
class ChainOutcome:
    """The result of verifying a chain."""

    reason: ChainReason
    link: str = ""
    """The link that failed; empty when the chain verified."""
    detail: str = ""
    keyids: tuple[str, ...] = ()
    subjects: tuple[dict[str, Any], ...] = ()
    links: tuple[dict[str, Any], ...] = ()
    """Each link checked so far: ``name``, ``kind`` and what it showed."""

    @property
    def verified(self) -> bool:
        """Return whether every link held."""
        return self.reason is ChainReason.VERIFIED

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON result."""
        return {
            "schema_version": RESULT_SCHEMA,
            "verified": self.verified,
            "reason": str(self.reason),
            "link": self.link,
            "detail": self.detail,
            "keyids": list(self.keyids),
            "subjects": list(self.subjects),
            "links": list(self.links),
        }


@dataclass(frozen=True)
class ChainInputs:
    """The files a chain links, as their bytes."""

    run_envelope: bytes
    spec: bytes | None = None
    approvals: tuple[bytes, ...] = ()
    records: tuple[tuple[str, bytes], ...] = ()
    """Decision records as ``(file name, content)``."""


def _statement(envelope_text: str | bytes) -> dict[str, Any]:
    text = envelope_text.decode("utf-8") if isinstance(envelope_text, bytes) else envelope_text
    lines = text.strip().splitlines()
    envelope = dsse.Envelope.from_json(lines[0] if lines else "")
    try:
        statement = json.loads(envelope.payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        msg = f"The payload is not JSON: {exc}"
        raise EvidenceError(msg) from exc
    if not isinstance(statement, dict) or statement.get("_type") != STATEMENT_TYPE:
        msg = "The payload is not an in-toto v1 statement."
        raise EvidenceError(msg)
    return statement


def _run_report(statement: dict[str, Any]) -> dict[str, Any]:
    predicate = statement.get("predicate")
    report = predicate.get("run_report") if isinstance(predicate, dict) else None
    if not isinstance(report, dict):
        msg = "The run evidence carries no run report."
        raise EvidenceError(msg)
    return report


def _run_spec_digest(report: dict[str, Any]) -> str:
    verification = report.get("verification")
    spec = verification.get("spec") if isinstance(verification, dict) else None
    return str(spec.get("digest") or "") if isinstance(spec, dict) else ""


def spec_frozen_digest(spec: bytes) -> tuple[str, str]:
    """Return a spec file's recorded ``frozen_sha256`` and the digest of its frozen sections.

    Raises:
        EvidenceError: The file is not text.
    """
    from agent_forge.agent.frozen_spec import _split_header, _split_sections, spec_digest

    try:
        header, body = _split_header(spec.decode("utf-8"))
    except UnicodeDecodeError as exc:
        msg = f"The spec is not UTF-8 text: {exc}"
        raise EvidenceError(msg) from exc
    return header.get("frozen_sha256", ""), spec_digest(_split_sections(body))


def _record_header(content: bytes) -> dict[str, str]:
    from agent_forge.agent.frozen_spec import _split_header

    try:
        return _split_header(content.decode("utf-8"))[0]
    except UnicodeDecodeError:
        return {}


def build_approval(
    run_envelope: bytes,
    signer: Signer,
    *,
    approver: str,
    decision: str = "approved",
    note: str = "",
    now: datetime | None = None,
) -> dsse.Envelope:
    """Return a signed approval of the change in *run_envelope*.

    The approval's subjects are the run's subjects, so it approves that patch
    and those outputs and nothing else. The signing key is the approver's
    identity; *approver* is the name shown next to it.

    Raises:
        EvidenceError: *run_envelope* is not signed run evidence, or *decision* is unknown.
    """
    if decision not in DECISIONS:
        msg = f"A decision is one of: {', '.join(DECISIONS)}."
        raise EvidenceError(msg)
    if not approver.strip():
        msg = "An approval needs the approver's name."
        raise EvidenceError(msg)
    run = _statement(run_envelope)
    report = _run_report(run)
    statement = {
        "_type": STATEMENT_TYPE,
        "subject": run.get("subject"),
        "predicateType": APPROVAL_PREDICATE_TYPE,
        "predicate": {
            "approver": approver.strip(),
            "decision": decision,
            "note": note,
            "approved_at": (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "run": {
                "envelope_sha256": sha256_hex(run_envelope),
                "run_id": report.get("run_id"),
            },
        },
    }
    return dsse.sign(statement_bytes(statement), signer)


def _approval_link(index: int, content: bytes) -> dict[str, Any]:
    statement = _statement(content)
    predicate = statement.get("predicate")
    if statement.get("predicateType") != APPROVAL_PREDICATE_TYPE or not isinstance(predicate, dict):
        msg = f"Approval {index} is not an approval statement."
        raise EvidenceError(msg)
    envelope = dsse.Envelope.from_json(content.decode("utf-8").strip().splitlines()[0])
    return {
        "kind": "approval",
        "name": f"approval:{index}",
        "file": f"approval-{index}.intoto.jsonl",
        "sha256": sha256_hex(content),
        "approver": str(predicate.get("approver") or ""),
        "decision": str(predicate.get("decision") or ""),
        "keyids": [sig.keyid for sig in envelope.signatures],
    }


def chain_files(inputs: ChainInputs) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    """Return the chain's links and the files they name, without the chain itself.

    Raises:
        EvidenceError: An input is not what its link needs, or the spec is not the run's.
    """
    run = _statement(inputs.run_envelope)
    report = _run_report(run)
    run_spec = _run_spec_digest(report)
    links: list[dict[str, Any]] = []
    files: dict[str, bytes] = {}
    if inputs.spec is not None:
        recorded, found = spec_frozen_digest(inputs.spec)
        if not found == recorded == run_spec:
            msg = (
                "The spec is not the one the run was checked against.\n"
                f"Run: {run_spec or 'no spec'}\nSpec file: {recorded or 'not frozen'} "
                f"(its sections give {found})"
            )
            raise EvidenceError(msg)
        links.append(
            {
                "kind": "spec",
                "name": "spec",
                "file": SPEC_FILE,
                "sha256": sha256_hex(inputs.spec),
                "frozen_sha256": found,
            }
        )
        files[SPEC_FILE] = inputs.spec
    elif run_spec:
        msg = f"The run was checked against the spec {run_spec}. Add it with --spec."
        raise EvidenceError(msg)
    links.append(
        {
            "kind": "run",
            "name": "run",
            "file": RUN_FILE,
            "sha256": sha256_hex(inputs.run_envelope),
            "run_id": report.get("run_id"),
            "spec_digest": run_spec,
        }
    )
    files[RUN_FILE] = inputs.run_envelope
    for index, content in enumerate(inputs.approvals, start=1):
        link = _approval_link(index, content)
        links.append(link)
        files[link["file"]] = content
    for index, (name, content) in enumerate(inputs.records, start=1):
        header = _record_header(content)
        safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name) or "record"
        file_name = f"record-{index}-{safe}"
        links.append(
            {
                "kind": "record",
                "name": f"record:{index}",
                "file": file_name,
                "sha256": sha256_hex(content),
                "record": header.get("record", ""),
                "title": header.get("title", ""),
                "status": header.get("status", ""),
            }
        )
        files[file_name] = content
    return links, files


def build_chain(inputs: ChainInputs, signer: Signer) -> dict[str, bytes]:
    """Return every file of a chain folder, ``chain.intoto.jsonl`` included.

    Raises:
        EvidenceError: An input is not what its link needs, or the spec is not the run's.
    """
    links, files = chain_files(inputs)
    statement = {
        "_type": STATEMENT_TYPE,
        "subject": _statement(inputs.run_envelope).get("subject"),
        "predicateType": CHAIN_PREDICATE_TYPE,
        "predicate": {"links": links},
    }
    envelope = dsse.sign(statement_bytes(statement), signer)
    files[CHAIN_FILE] = (envelope.to_json() + "\n").encode("utf-8")
    return files


def write_chain(files: dict[str, bytes], folder: Path) -> Path:
    """Write a chain's *files* into *folder* and return the chain file's path.

    Raises:
        EvidenceError: *folder* already holds a chain.
    """
    target = folder / CHAIN_FILE
    if target.exists():
        msg = f"{target} exists; choose another folder."
        raise EvidenceError(msg)
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (folder / name).write_bytes(content)
    return target


@dataclass
class _Check:
    keys: list[PublicKey]
    approver_keys: list[PublicKey]
    files: dict[str, bytes]
    keyids: tuple[str, ...] = ()
    subjects: tuple[dict[str, Any], ...] = ()
    done: list[dict[str, Any]] = field(default_factory=list)
    run_report: dict[str, Any] = field(default_factory=dict)
    run_sha256: str = ""
    approved: int = 0

    def end(self, reason: ChainReason, link: str = "", detail: str = "") -> ChainOutcome:
        return ChainOutcome(reason, link, detail, self.keyids, self.subjects, tuple(self.done))


def _pairs(subjects: object) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for entry in subjects if isinstance(subjects, list) else []:
        digest = entry.get("digest") if isinstance(entry, dict) else None
        if isinstance(digest, dict):
            pairs.add((str(entry.get("name")), str(digest.get("sha256"))))
    return pairs


def _check_run(link: dict[str, Any], content: bytes, check: _Check) -> tuple[ChainReason, str]:
    outcome = verify_envelope(content, check.keys)
    if not outcome.verified:
        return ChainReason.LINK_INVALID, f"{outcome.reason}: {outcome.detail}"
    if _pairs(list(outcome.subjects)) != _pairs(list(check.subjects)):
        return ChainReason.LINK_MISMATCH, "The run's subjects are not the chain's subjects."
    check.run_report = _run_report(_statement(content))
    check.run_sha256 = sha256_hex(content)
    if _run_spec_digest(check.run_report) != str(link.get("spec_digest") or ""):
        return ChainReason.LINK_MISMATCH, "The chain records another spec digest for this run."
    return ChainReason.VERIFIED, f"run {outcome.run_id}, check {outcome.check_reason}"


def _check_spec(link: dict[str, Any], content: bytes, check: _Check) -> tuple[ChainReason, str]:
    recorded, found = spec_frozen_digest(content)
    if found != _run_spec_digest(check.run_report):
        return ChainReason.LINK_MISMATCH, "The run was not checked against this spec."
    if found != recorded or found != link.get("frozen_sha256"):
        return (
            ChainReason.LINK_MISMATCH,
            f"The spec's frozen sections give {found}, not the approved {recorded or 'digest'}.",
        )
    return ChainReason.VERIFIED, f"frozen {found[:12]}"


def _check_approval(content: bytes, check: _Check) -> tuple[ChainReason, str]:
    envelope = dsse.Envelope.from_json(content.decode("utf-8").strip().splitlines()[0])
    signers = dsse.verified_keyids(envelope, check.approver_keys)
    if not signers:
        return ChainReason.LINK_INVALID, "No trusted approver key signed this approval."
    statement = _statement(content)
    predicate = statement.get("predicate")
    if statement.get("predicateType") != APPROVAL_PREDICATE_TYPE or not isinstance(predicate, dict):
        return ChainReason.LINK_INVALID, "The file is not an approval statement."
    run = predicate.get("run")
    approved_run = run.get("envelope_sha256") if isinstance(run, dict) else None
    if approved_run != check.run_sha256 or _pairs(statement.get("subject")) != _pairs(
        list(check.subjects)
    ):
        return ChainReason.LINK_MISMATCH, "The approval is for another run or another change."
    decision = str(predicate.get("decision") or "")
    if decision == "approved":
        check.approved += 1
    return ChainReason.VERIFIED, f"{predicate.get('approver')} {decision} (key {signers[0][:12]})"


def _check_link(link: dict[str, Any], check: _Check) -> tuple[ChainReason, str]:
    content = check.files.get(str(link.get("file")))
    if content is None:
        return ChainReason.LINK_MISSING, f"The file {link.get('file')} is not in the chain folder."
    if sha256_hex(content) != link.get("sha256"):
        return ChainReason.LINK_CHANGED, f"{link.get('file')} differs from the signed digest."
    kind = link.get("kind")
    try:
        if kind == "run":
            return _check_run(link, content, check)
        if kind == "spec":
            return _check_spec(link, content, check)
        if kind == "approval":
            return _check_approval(content, check)
    except (EvidenceError, UnicodeDecodeError, IndexError) as exc:
        return ChainReason.LINK_INVALID, str(exc)
    return ChainReason.VERIFIED, str(link.get("title") or link.get("file"))


def _ordered(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return *links* with the run first: the other links are checked against it."""
    order = {"run": 0, "spec": 1, "approval": 2}
    return sorted(links, key=lambda link: order.get(str(link.get("kind")), 3))


def verify_chain(
    files: dict[str, bytes],
    keys: list[PublicKey],
    *,
    approver_keys: list[PublicKey] | None = None,
    require_approval: bool = False,
) -> ChainOutcome:
    """Verify a chain folder given as *files* (file name to bytes).

    Args:
        files: The folder's files, ``chain.intoto.jsonl`` among them.
        keys: Trusted keys for the chain and for the run evidence.
        approver_keys: Trusted approvers' keys. An approval in the chain must
            be signed by one of them.
        require_approval: Fail unless a trusted approver approved the change.
    """
    check = _Check(keys, approver_keys or [], files)
    chain = files.get(CHAIN_FILE)
    if chain is None:
        return check.end(ChainReason.LINK_MISSING, CHAIN_LINK, f"There is no {CHAIN_FILE}.")
    try:
        envelope = dsse.Envelope.from_json(chain.decode("utf-8").strip().splitlines()[0])
        check.keyids = tuple(dsse.verified_keyids(envelope, keys))
        statement = _statement(chain)
    except (EvidenceError, UnicodeDecodeError, IndexError) as exc:
        return check.end(ChainReason.CHAIN_INVALID, CHAIN_LINK, str(exc))
    if envelope.payload_type != dsse.PAYLOAD_TYPE or not check.keyids:
        return check.end(
            ChainReason.CHAIN_INVALID,
            CHAIN_LINK,
            f"{VerifyReason.NO_VALID_SIGNATURE}: no trusted key signed the chain.",
        )
    predicate = statement.get("predicate")
    links = predicate.get("links") if isinstance(predicate, dict) else None
    if statement.get("predicateType") != CHAIN_PREDICATE_TYPE or not isinstance(links, list):
        return check.end(ChainReason.CHAIN_INVALID, CHAIN_LINK, "The file is not a change chain.")
    check.subjects = tuple(s for s in statement.get("subject") or [] if isinstance(s, dict))
    typed = [link for link in links if isinstance(link, dict)]
    if len(typed) != len(links) or sum(link.get("kind") == "run" for link in typed) != 1:
        return check.end(ChainReason.CHAIN_INVALID, CHAIN_LINK, "A chain has exactly one run.")
    for link in _ordered(typed):
        name = str(link.get("name"))
        reason, detail = _check_link(link, check)
        if reason is not ChainReason.VERIFIED:
            return check.end(reason, name, detail)
        check.done.append({"name": name, "kind": link.get("kind"), "detail": detail})
    run_spec = _run_spec_digest(check.run_report)
    if run_spec and not any(link.get("kind") == "spec" for link in typed):
        return check.end(
            ChainReason.LINK_MISSING, "spec", f"The run used the spec {run_spec}; it is not here."
        )
    if require_approval and check.approved == 0:
        return check.end(
            ChainReason.APPROVAL_MISSING, "approval", "No trusted approver approved this change."
        )
    return check.end(ChainReason.VERIFIED, detail=f"{len(typed)} links hold.")
