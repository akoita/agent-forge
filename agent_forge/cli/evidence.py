"""``agent-forge evidence``: make signing keys and sign saved run reports (#850)."""

from __future__ import annotations

import os
from pathlib import Path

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
