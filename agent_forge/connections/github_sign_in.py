"""Sign in to GitHub so that Agent Forge can push a branch and open a pull request.

Studio and the terminal both ask with these functions when a pull request needs a
sign-in (ADR-064). The token stays on the host, in the user's credential store: it is
never returned, logged or passed to a sandbox. Nothing is read from the GitHub CLI
until the user chooses it.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
from dataclasses import asdict, dataclass
from typing import Any, Literal

import httpx

from agent_forge.auth import CredentialStore, github_cli_token, resolve_github_token
from agent_forge.connections.model import ConnectionSetupError
from agent_forge.connections.service import from_catalog
from agent_forge.connections.store import ConnectionStore
from agent_forge.host_programs import find_program

SignInSource = Literal["token", "gh"]

#: GitHub's form with the permissions that pull requests and the agents' tools need.
FORM_URL = (
    "https://github.com/settings/personal-access-tokens/new?name=Agent+Forge"
    "&contents=write&pull_requests=write&issues=write&actions=read"
)

_REFUSED = re.compile(
    r"\b40[13]\b|Authentication failed|Permission to \S+ denied|"
    r"access to repository not granted|could not read Username|Invalid username",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SignInOffer:
    """What to show a user who has to sign in. It holds no secret."""

    repo: str
    token_url: str
    token_help: str
    gh: bool
    """The GitHub CLI on this computer is signed in, so its sign-in can be used."""

    def as_dict(self) -> dict[str, Any]:
        """The offer as plain data, for Studio."""
        return asdict(self)


def sign_in_offer(repo: str) -> SignInOffer:
    """Describe the ways to sign in for *repo* (``owner/name``)."""
    owner, _, name = repo.partition("/")
    return SignInOffer(
        repo=repo,
        token_url=FORM_URL,
        token_help=(
            f"Choose {owner} as the resource owner and only the {name} repository. "
            "The permissions are already filled in. The same sign-in serves the agents if you "
            "connect GitHub; they still ask before each change."
        ),
        gh=github_cli_signed_in(),
    )


def github_cli_signed_in() -> bool:
    """Whether the GitHub CLI has a sign-in for github.com. Its token is not read."""
    program = find_program("gh")
    if program is None:
        return False
    try:
        proc = subprocess.run(  # noqa: S603
            [program, "auth", "token", "--hostname", "github.com"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def explain_refusal(error: str, repo: str, *, needs: str) -> tuple[str, bool]:
    """Say what a refused push or pull request lacks, and whether a new sign-in can help.

    Args:
        error: What git or GitHub answered.
        repo: The repository, as ``owner/name``.
        needs: The permission the step needs, in GitHub's words.

    Returns:
        The message, and True when the refused token is a saved one. A token from the
        environment wins over a saved one, so signing in again would change nothing.
    """
    _token, source = resolve_github_token()
    if source == "none" or "rate limit" in error.lower() or not _REFUSED.search(error):
        return error, False
    saved = source == "store"
    whose = "Your GitHub sign-in" if saved else f"The token in {source.removeprefix('env:')}"
    return (
        f"{whose} is not allowed to do this on {repo}. It needs read and write access to "
        f"{needs}. GitHub said: {error}"
    ), saved


async def sign_in(
    repo: str,
    *,
    source: SignInSource,
    token: str = "",
    store: CredentialStore | None = None,
) -> None:
    """Check a sign-in against *repo* and keep it. A sign-in that fails is not kept.

    Args:
        repo: The ``owner/name`` the pull request is for.
        source: ``token`` for one the user pasted, ``gh`` for the GitHub CLI's own.
            Pass ``gh`` only after the user agreed to it.
        token: The pasted token.
        store: Where to keep it. Defaults to the user's credential store.

    Raises:
        ConnectionSetupError: The sign-in is missing or cannot be used for *repo*.
    """
    if source == "gh":
        try:
            token = await asyncio.to_thread(github_cli_token)
        except RuntimeError as exc:
            raise ConnectionSetupError(str(exc)) from exc
    token = token.strip()
    if not token:
        msg = "The token is empty."
        raise ConnectionSetupError(msg)
    if not (token.isascii() and token.isprintable()) or " " in token:
        msg = "That does not look like a token. Copy it from GitHub again."
        raise ConnectionSetupError(msg)
    await _check(repo, token)
    keep = ConnectionStore(credentials=store)
    await asyncio.to_thread(keep.save_token, from_catalog("github"), token)


async def _check(repo: str, token: str) -> None:
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            answer = await client.get(f"https://api.github.com/repos/{repo}", headers=headers)
    except httpx.HTTPError as exc:
        msg = f"Could not reach GitHub to check the sign-in ({type(exc).__name__}). Try again."
        raise ConnectionSetupError(msg) from exc
    if answer.status_code == 401:
        msg = "GitHub did not accept this sign-in. It may be mistyped, expired or revoked."
        raise ConnectionSetupError(msg)
    if answer.status_code in (403, 404):
        msg = f"This sign-in cannot reach {repo}. Give it access to that repository."
        raise ConnectionSetupError(msg)
    if answer.status_code != 200:
        msg = f"GitHub answered {answer.status_code} while checking the sign-in. Try again."
        raise ConnectionSetupError(msg)
    if answer.json().get("permissions", {}).get("push") is False:
        msg = f"This account cannot push to {repo}."
        raise ConnectionSetupError(msg)


__all__ = [
    "SignInOffer",
    "SignInSource",
    "explain_refusal",
    "github_cli_signed_in",
    "sign_in",
    "sign_in_offer",
]
