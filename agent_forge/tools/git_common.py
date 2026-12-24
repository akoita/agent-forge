"""Shared helpers for git-aware tools."""

from __future__ import annotations

import posixpath
import re
import shlex
from urllib.parse import urlparse

from agent_forge.auth import github_sign_in_asks, resolve_github_token
from agent_forge.tools.base import WORKSPACE_ROOT, Tool, validate_path

_BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_REVISION_RE = re.compile(r"^[A-Za-z0-9._/@~^:-]+$")


class GitHubWriteTool(Tool):
    """A host tool that writes to GitHub with the user's sign-in.

    A sign-in made through Connections or Open PR promises to ask before each write.
    With one, a person answers every call, even at Full access.
    """

    @property
    def requires_approval(self) -> bool:
        """Whether this sign-in promises to ask. Other rules may still gate the call."""
        return github_sign_in_asks()

    @property
    def approval_mode(self) -> str:
        """``prompt`` when it promises to ask, so automatic approval never covers it."""
        return "prompt" if github_sign_in_asks() else "inherit"

    @property
    def approval_category(self) -> str:
        """The category of changes in connected services, which is never remembered."""
        from agent_forge.agent.approvals import CONNECTION_CHANGE_CATEGORY

        return CONNECTION_CHANGE_CATEGORY

    @property
    def no_approver_reason(self) -> str:
        """Why the call is refused when nobody can answer."""
        if not github_sign_in_asks():
            return ""
        return (
            "This GitHub sign-in asks a person before each write. For unattended runs, set "
            "GITHUB_TOKEN or use 'agent-forge auth login github'."
        )


def resolve_git_path(path: str, root: str = WORKSPACE_ROOT) -> str:
    """Validate a workspace path and convert it to a git-relative pathspec."""
    resolved = validate_path(path, root)
    if resolved == root:
        return "."
    return posixpath.relpath(resolved, root)


def validate_ref_name(ref: str, *, field_name: str) -> str:
    """Validate a git ref or branch name used by tool arguments."""
    value = ref.strip()
    if not value:
        msg = f"Missing required argument: {field_name}"
        raise ValueError(msg)
    if value.startswith("-"):
        msg = f"Invalid {field_name}: cannot start with '-'"
        raise ValueError(msg)
    if ".." in value or value.endswith("/") or value.startswith("/") or "@{" in value:
        msg = f"Invalid {field_name}: '{ref}'"
        raise ValueError(msg)
    if not _BRANCH_NAME_RE.fullmatch(value):
        msg = f"Invalid {field_name}: '{ref}'"
        raise ValueError(msg)
    return value


def validate_revision(revision: str, *, field_name: str) -> str:
    """Validate a git revision expression used for diff-style lookups."""
    value = revision.strip()
    if not value:
        msg = f"Missing required argument: {field_name}"
        raise ValueError(msg)
    if value.startswith("-") or ".." in value or "@{" in value:
        msg = f"Invalid {field_name}: '{revision}'"
        raise ValueError(msg)
    if not _REVISION_RE.fullmatch(value):
        msg = f"Invalid {field_name}: '{revision}'"
        raise ValueError(msg)
    return value


def quote_pathspec(pathspec: str) -> str:
    """Quote a git pathspec for shell execution."""
    return shlex.quote(pathspec)


def github_token() -> str | None:
    """Return a GitHub API token from env vars or the host credential store."""
    token, _source = resolve_github_token()
    return token


def parse_github_repo(remote_url: str) -> str:
    """Parse an origin remote URL into owner/repo form."""
    remote = remote_url.strip()
    if not remote:
        msg = "Unable to determine GitHub repository from git remote."
        raise ValueError(msg)

    if remote.startswith("git@github.com:"):
        suffix = remote.removeprefix("git@github.com:")
    else:
        parsed = urlparse(remote)
        if parsed.netloc != "github.com":
            msg = f"Unsupported git remote host: '{remote}'"
            raise ValueError(msg)
        suffix = parsed.path.lstrip("/")

    if suffix.endswith(".git"):
        suffix = suffix[:-4]

    parts = [part for part in suffix.split("/") if part]
    if len(parts) != 2:
        msg = f"Unsupported GitHub remote format: '{remote}'"
        raise ValueError(msg)
    return "/".join(parts)
