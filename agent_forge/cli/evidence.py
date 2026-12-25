"""``agent-forge evidence``: keys, signed run reports, approvals and chains (#850, #851)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import click
from rich.markup import escape

from agent_forge.cli._console import console, err_console


@click.group("evidence")
def evidence_group() -> None:
    """Sign run reports as in-toto statements in DSSE envelopes."""


@evidence_group.command("keygen")
@click.argument("prefix", type=click.Path(dir_okay=False, path_type=Path))
@click.option(
    "--algorithm",
    type=click.Choice(["ecdsa-p256", "ed25519"]),
    default="ecdsa-p256",
    show_default=True,
    help="Key type. ECDSA P-256 is what cosign and most in-toto tools expect.",
)
@click.option(
    "--password-env",
    default="AGENT_FORGE_EVIDENCE_KEY_PASSWORD",
    show_default=True,
    help="Encrypt the private key with the password in this variable, when it is set.",
)
def keygen(prefix: Path, algorithm: str, password_env: str) -> None:
    """Write PREFIX.key (private, mode 0600) and PREFIX.pub (public)."""
    from agent_forge.evidence.keys import generate_private_key, private_key_pem
    from agent_forge.evidence.statement import EvidenceError

    private_path = prefix.with_name(prefix.name + ".key")
    public_path = prefix.with_name(prefix.name + ".pub")
    for path in (private_path, public_path):
        if path.exists():
            raise click.ClickException(f"{path} exists; choose another prefix.")
    password = os.environ.get(password_env) if password_env else None
    try:
        key = generate_private_key(algorithm)  # type: ignore[arg-type]
        pem = private_key_pem(key, password.encode("utf-8") if password else None)
    except EvidenceError as exc:
        raise click.ClickException(str(exc)) from exc
    descriptor = os.open(private_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(pem)
    public_path.write_bytes(key.public_key().to_pem())
    console.print(f"Private key: {private_path}{' (encrypted)' if password else ''}")
    console.print(f"Public key:  {public_path}")
    console.print(f"Key id:      {key.keyid}")


@evidence_group.command("sign")
@click.argument("report", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--key",
    "key_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="PEM private key. Defaults to evidence.signing_key.",
)
@click.option("--keyless", is_flag=True, help="Sign through Sigstore with an OIDC identity.")
@click.option(
    "--output",
    "-o",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Where to write the result. Defaults to REPORT.intoto.jsonl or REPORT.sigstore.json.",
)
def sign(report: Path, key_path: Path | None, keyless: bool, output: Path | None) -> None:
    """Sign a saved agent-forge-run-result-v1 REPORT."""
    from agent_forge.config import load_config
    from agent_forge.evidence.signing import sign_saved_report
    from agent_forge.evidence.statement import EvidenceError

    if keyless and key_path is not None:
        raise click.UsageError("Use --key or --keyless, not both.")
    settings = load_config().evidence.model_copy()
    if keyless:
        settings.signing = "keyless"
    elif key_path is not None:
        settings.signing, settings.signing_key = "key", str(key_path)
    elif settings.signing == "off":
        settings.signing = "key"
    try:
        signed = sign_saved_report(report, settings, output=output)
    except EvidenceError as exc:
        err_console.print(f"[red]Not signed:[/red] {escape(str(exc))}")
        raise SystemExit(1) from exc
    if signed is not None:
        keyid = f" key {signed.keyid}" if signed.keyid else ""
        console.print(f"Signed ({signed.mode}{keyid}): {signed.path}", soft_wrap=True)


_FILE = click.Path(exists=True, dir_okay=False, path_type=Path)
_KEY_HELP = "PEM private key. Defaults to evidence.signing_key."


def _signer(key_path: Path | None) -> Any:
    """Return the private key at *key_path*, or the configured signing key."""
    from agent_forge.config import load_config
    from agent_forge.evidence.keys import load_private_key_file
    from agent_forge.evidence.statement import EvidenceError

    settings = load_config().evidence
    chosen = key_path or (Path(settings.signing_key).expanduser() if settings.signing_key else None)
    if chosen is None:
        msg = "Give a private key with --key, or set evidence.signing_key."
        raise EvidenceError(msg)
    return load_private_key_file(chosen, settings.key_password_env)


def _read(path: Path) -> bytes:
    from agent_forge.evidence.statement import EvidenceError

    try:
        return path.read_bytes()
    except OSError as exc:
        msg = f"Cannot read {path}: {exc.strerror}"
        raise EvidenceError(msg) from exc


@evidence_group.command("approve")
@click.argument("run_evidence", type=_FILE)
@click.option("--as", "approver", required=True, help="Your name, shown next to your key.")
@click.option("--key", "key_path", type=_FILE, help=_KEY_HELP)
@click.option("--reject", is_flag=True, help="Record a rejection instead of an approval.")
@click.option("--note", default="", help="A sentence on why.")
@click.option("--output", "-o", type=click.Path(dir_okay=False, path_type=Path))
def approve(
    run_evidence: Path,
    approver: str,
    key_path: Path | None,
    reject: bool,
    note: str,
    output: Path | None,
) -> None:
    """Sign your approval of the change in RUN_EVIDENCE, a signed run report."""
    from agent_forge.evidence.chain import build_approval
    from agent_forge.evidence.statement import EvidenceError

    try:
        signer = _signer(key_path)
        envelope = build_approval(
            _read(run_evidence),
            signer,
            approver=approver,
            decision="rejected" if reject else "approved",
            note=note,
        )
    except EvidenceError as exc:
        err_console.print(f"[red]Not signed:[/red] {escape(str(exc))}")
        raise SystemExit(1) from exc
    target = output or run_evidence.with_name(
        f"{run_evidence.name.removesuffix('.intoto.jsonl')}.approval-{signer.keyid[:8]}.intoto.jsonl"
    )
    target.write_text(envelope.to_json() + "\n", encoding="utf-8")
    console.print(f"Approval signed (key {signer.keyid}): {target}", soft_wrap=True)


@evidence_group.command("chain")
@click.argument("run_evidence", type=_FILE)
@click.option("--spec", "spec_path", type=_FILE, help="The approved spec the run was checked by.")
@click.option("--approval", "approvals", multiple=True, type=_FILE, help="A signed approval.")
@click.option("--record", "records", multiple=True, type=_FILE, help="A decision record.")
@click.option("--key", "key_path", type=_FILE, help=_KEY_HELP)
@click.option(
    "--output",
    "-o",
    type=click.Path(file_okay=False, path_type=Path),
    help="Folder to write. Defaults to RUN_EVIDENCE's name with .chain.",
)
def chain(
    run_evidence: Path,
    spec_path: Path | None,
    approvals: tuple[Path, ...],
    records: tuple[Path, ...],
    key_path: Path | None,
    output: Path | None,
) -> None:
    """Link RUN_EVIDENCE with its spec, approvals and records in one signed folder."""
    from agent_forge.evidence.chain import ChainInputs, build_chain, write_chain
    from agent_forge.evidence.statement import EvidenceError

    folder = output or run_evidence.with_name(
        run_evidence.name.removesuffix(".intoto.jsonl") + ".chain"
    )
    try:
        inputs = ChainInputs(
            run_envelope=_read(run_evidence),
            spec=None if spec_path is None else _read(spec_path),
            approvals=tuple(_read(path) for path in approvals),
            records=tuple((path.name, _read(path)) for path in records),
        )
        files = build_chain(inputs, _signer(key_path))
        target = write_chain(files, folder)
    except EvidenceError as exc:
        err_console.print(f"[red]No chain:[/red] {escape(str(exc))}")
        raise SystemExit(1) from exc
    console.print(f"Chain of {len(files) - 1} links: {target}", soft_wrap=True)


@evidence_group.command("verify-chain")
@click.argument("folder", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--key", "keys", multiple=True, type=_FILE, help="Trusted public key PEM.")
@click.option(
    "--approver-key", "approver_keys", multiple=True, type=_FILE, help="A trusted approver's key."
)
@click.option("--require-approval", is_flag=True, help="Fail unless an approver approved.")
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["json", "text"]),
    default="text",
    show_default=True,
)
def verify_chain_command(
    folder: Path,
    keys: tuple[Path, ...],
    approver_keys: tuple[Path, ...],
    require_approval: bool,
    output_format: str,
) -> None:
    """Check every link of the chain in FOLDER.

    Exits 0 when verified, 1 when not, 2 when the input cannot be checked.
    """
    import json

    from agent_forge.evidence.chain import verify_chain
    from agent_forge.evidence.keys import load_public_key
    from agent_forge.evidence.statement import EvidenceError

    try:
        if not keys:
            msg = "A chain needs at least one --key."
            raise EvidenceError(msg)
        outcome = verify_chain(
            {path.name: _read(path) for path in sorted(folder.iterdir()) if path.is_file()},
            [load_public_key(_read(path)) for path in keys],
            approver_keys=[load_public_key(_read(path)) for path in approver_keys],
            require_approval=require_approval,
        )
    except EvidenceError as exc:
        err_console.print(f"[red]Cannot verify:[/red] {escape(str(exc))}")
        raise SystemExit(2) from exc
    if output_format == "json":
        click.echo(json.dumps(outcome.to_dict(), indent=2))
    else:
        for link in outcome.links:
            click.echo(f"ok   {link['name']}: {link['detail']}")
        if outcome.verified:
            click.echo(f"VERIFIED: {outcome.detail}")
        else:
            click.echo(f"FAIL {outcome.link}: {outcome.detail}")
            click.echo(f"NOT VERIFIED ({outcome.reason}): link {outcome.link}")
    raise SystemExit(0 if outcome.verified else 1)
