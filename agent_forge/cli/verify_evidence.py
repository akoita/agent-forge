"""``agent-forge verify-evidence``: check a signed run report offline (#852)."""

from __future__ import annotations

import json
from pathlib import Path

import click
from rich.markup import escape

from agent_forge.cli._console import err_console

_FILE = click.Path(exists=True, dir_okay=False, path_type=Path)


@click.command("verify-evidence")
@click.argument("path", type=_FILE)
@click.option("--key", "keys", multiple=True, type=_FILE, help="Trusted public key PEM.")
@click.option(
    "--subject-file",
    "subject_files",
    multiple=True,
    type=_FILE,
    help="A file that must match a signed subject, such as change.patch.",
)
@click.option("--require-passed", is_flag=True, help="Fail unless the run's check passed.")
@click.option("--certificate-oidc-issuer", default="", help="Keyless: required OIDC issuer.")
@click.option("--certificate-oidc-issuer-regexp", default="", help="Keyless: issuer pattern.")
@click.option("--certificate-identity", default="", help="Keyless: required signer identity.")
@click.option("--certificate-identity-regexp", default="", help="Keyless: identity pattern.")
@click.option("--trusted-root", type=_FILE, help="Keyless: Sigstore trusted_root.json (offline).")
@click.option(
    "--builtin", is_flag=True, help="Use the built-in Python verifier even if forge-verify exists."
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["json", "text"]),
    default="text",
    show_default=True,
)
def verify_evidence(
    path: Path,
    keys: tuple[Path, ...],
    subject_files: tuple[Path, ...],
    require_passed: bool,
    certificate_oidc_issuer: str,
    certificate_oidc_issuer_regexp: str,
    certificate_identity: str,
    certificate_identity_regexp: str,
    trusted_root: Path | None,
    builtin: bool,
    output_format: str,
) -> None:
    """Check the signature, subjects and result of a signed run report at PATH.

    Exits 0 when verified, 1 when not, 2 when the input cannot be checked.
    """
    from agent_forge.evidence.check import EXIT_USAGE, CheckRequest, check_evidence
    from agent_forge.evidence.statement import EvidenceError

    request = CheckRequest(
        path=path,
        keys=list(keys),
        subject_files=list(subject_files),
        require_passed=require_passed,
        oidc_issuer=certificate_oidc_issuer,
        oidc_issuer_regexp=certificate_oidc_issuer_regexp,
        identity=certificate_identity,
        identity_regexp=certificate_identity_regexp,
        trusted_root=trusted_root,
    )
    try:
        checked = check_evidence(request, prefer_binary=not builtin)
    except EvidenceError as exc:
        err_console.print(f"[red]Cannot verify:[/red] {escape(str(exc))}")
        raise SystemExit(EXIT_USAGE) from exc
    result = checked.result
    if output_format == "json":
        click.echo(json.dumps(result, indent=2))
    else:
        status = "VERIFIED" if result.get("verified") else "NOT VERIFIED"
        click.echo(f"{status} ({result.get('reason')}): {result.get('detail')}")
        click.echo(
            f"Run {result.get('run_id')}: state {result.get('run_state')}, "
            f"check {result.get('check_reason')} (verifier: {checked.verifier})"
        )
    raise SystemExit(checked.exit_code)
