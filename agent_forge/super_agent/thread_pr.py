"""Open a pull request for a Super-Agent thread's branch.

The branch is pushed from the host with the user's GitHub credentials, then a
pull request is opened against the branch the user has checked out. Tokens
never reach a sandbox, and the user's working tree is not touched.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_forge.agent.private_details import without_private_details
from agent_forge.connections.github_sign_in import explain_refusal
from agent_forge.host_git import safe_git_argv
from agent_forge.tools.create_pr import CreatePRTool
from agent_forge.tools.git_common import github_token, parse_github_repo
from agent_forge.tools.git_push import GitPushTool

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.sandbox.base import Sandbox

_PR_URL_RE = re.compile(r"https://github\.com/\S+/pull/\d+")


class PullRequestError(RuntimeError):
    """The pull request could not be opened; the message says why, in plain words."""


class GitHubSignInError(PullRequestError):
    """There is no GitHub sign-in, or GitHub refused the saved one.

    Attributes:
        repo: The ``owner/name`` the sign-in is for.
    """

    def __init__(self, message: str, *, repo: str) -> None:
        super().__init__(message)
        self.repo = repo


@dataclass
class _HostOnly:
    """Stands in for a sandbox: these tools only need the folder on the host."""

    host_workspace_path: str


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(  # noqa: S603
        safe_git_argv(root, *args),
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise PullRequestError(proc.stderr.strip() or f"git {args[0]} failed")
    return proc.stdout.strip()


def github_repo(root: Path) -> str:
    """The ``owner/name`` of *root*'s ``origin`` on GitHub.

    Raises:
        PullRequestError: There is no ``origin``, or it is not on GitHub.
    """
    try:
        remote_url = _git(root, "remote", "get-url", "origin")
    except PullRequestError as exc:
        raise PullRequestError(
            "This folder has no 'origin' remote to open a pull request on."
        ) from exc
    try:
        return parse_github_repo(remote_url)
    except ValueError as exc:
        raise PullRequestError("Pull requests need an 'origin' remote on GitHub.") from exc


async def open_pull_request(root: Path, *, branch: str, title: str, body: str) -> str:
    """Push *branch* to ``origin`` and open a pull request into the current branch.

    Args:
        root: The user's repository.
        branch: The thread's branch.
        title: Pull request title.
        body: Pull request description.

    Returns:
        The pull request's URL.

    Raises:
        GitHubSignInError: There is no sign-in, or GitHub refused the saved one.
        PullRequestError: No GitHub remote, or GitHub refused the pull request.
    """
    repo = github_repo(root)
    base = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if base == "HEAD":
        raise PullRequestError(
            "Check out a branch first: the pull request needs one to merge into."
        )
    if not github_token():  # before the push, so that nothing is half done
        raise GitHubSignInError("Sign in to GitHub to open this pull request.", repo=repo)
    host = _HostOnly(str(root))
    sandbox: Sandbox = host  # type: ignore[assignment]
    pushed = await GitPushTool().execute(
        {"remote": "origin", "branch": branch, "set_upstream": False}, sandbox
    )
    if pushed.exit_code != 0:
        raise _failure(f"Could not push {branch}: {pushed.error}", repo, needs="Contents")
    title = without_private_details(title, project_folder=root)
    body = without_private_details(body, project_folder=root)
    created = await CreatePRTool().execute(
        {"title": title, "body": body, "head": branch, "base": base, "repo": repo}, sandbox
    )
    if created.exit_code != 0:
        raise _failure(
            created.error or "GitHub did not open the pull request.", repo, needs="Pull requests"
        )
    match = _PR_URL_RE.search(created.output)
    return match.group(0) if match else created.output.strip()


def _failure(error: str, repo: str, *, needs: str) -> PullRequestError:
    message, sign_in_helps = explain_refusal(error, repo, needs=needs)
    return GitHubSignInError(message, repo=repo) if sign_in_helps else PullRequestError(message)


def _remote_kind(root: Path) -> str:
    """``github`` for a GitHub origin, ``other`` for another origin, ``""`` for none."""
    proc = subprocess.run(  # noqa: S603
        safe_git_argv(root, "remote", "get-url", "origin"),
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return ""
    try:
        parse_github_repo(proc.stdout.strip())
    except ValueError:
        return "other"
    return "github"


def folder_info(root: Path) -> dict[str, object]:
    """How threads can land in *root*: whether it is a git repo and has a GitHub remote."""
    inside = subprocess.run(  # noqa: S603
        safe_git_argv(root, "rev-parse", "--show-toplevel"),
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if inside.returncode != 0:
        return {"git": False, "remote": "", "branch": ""}
    branch = subprocess.run(  # noqa: S603
        safe_git_argv(root, "symbolic-ref", "--quiet", "--short", "HEAD"),
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "git": True,
        "remote": _remote_kind(root),
        "branch": branch.stdout.strip() if branch.returncode == 0 else "",
    }


_PR_PARTS_RE = re.compile(r"https://github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)")


async def pull_request_state(pr_url: str) -> dict[str, str]:
    """Read a pull request's state from GitHub: ``open``, ``closed`` or ``merged``.

    Returns:
        ``{"state": ..., "merge_commit": sha or ""}``.

    Raises:
        PullRequestError: The URL is not a GitHub pull request, or GitHub did not answer.
    """
    import httpx

    match = _PR_PARTS_RE.match(pr_url.strip())
    if match is None:
        raise PullRequestError("Not a GitHub pull request URL.")
    repo, number = match.group(1), match.group(2)
    headers = {"Accept": "application/vnd.github+json"}
    token = github_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"https://api.github.com/repos/{repo}/pulls/{number}", headers=headers
            )
    except httpx.HTTPError as exc:
        raise PullRequestError(f"Could not reach GitHub: {exc}") from exc
    if resp.status_code != 200:
        raise PullRequestError(f"GitHub answered {resp.status_code} for {pr_url}.")
    data = resp.json()
    if data.get("merged"):
        return {"state": "merged", "merge_commit": str(data.get("merge_commit_sha") or "")}
    return {"state": str(data.get("state") or "open"), "merge_commit": ""}


class IssueComments:
    """Reads and writes one issue's comments with the host's GitHub token (#843).

    Args:
        repo: ``owner/name``.
        api_url: The REST API root, ``https://api.github.com`` on github.com.
        transport: An httpx transport, for tests.
    """

    def __init__(self, repo: str, *, api_url: str, transport: object | None = None) -> None:
        self._repo = repo
        self._api_url = api_url.rstrip("/")
        self._transport = transport

    def _client(self) -> Any:
        import httpx

        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = github_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return httpx.AsyncClient(timeout=20, headers=headers, transport=self._transport)  # type: ignore[arg-type]

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        import httpx

        try:
            async with self._client() as client:
                resp = await client.request(method, f"{self._api_url}{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise PullRequestError(f"Could not reach GitHub: {exc}") from exc
        if resp.status_code not in {200, 201}:
            raise PullRequestError(f"GitHub answered {resp.status_code} on {method} {path}.")
        return resp.json()

    async def find(self, number: int, marker: str) -> int | None:
        """Return the id of the first comment on issue *number* containing *marker*."""
        for page in range(1, 11):
            items = await self._call(
                "GET",
                f"/repos/{self._repo}/issues/{number}/comments",
                params={"per_page": "100", "page": str(page)},
            )
            for item in items:
                if marker in str(item.get("body") or ""):
                    return int(item["id"])
            if len(items) < 100:
                return None
        return None

    async def create(self, number: int, body: str) -> int:
        """Post *body* on issue *number* and return the comment id."""
        data = await self._call(
            "POST", f"/repos/{self._repo}/issues/{number}/comments", json={"body": body}
        )
        return int(data["id"])

    async def update(self, comment_id: int, body: str) -> None:
        """Replace the text of comment *comment_id*."""
        await self._call(
            "PATCH", f"/repos/{self._repo}/issues/comments/{comment_id}", json={"body": body}
        )


def pull_current_branch(root: Path) -> str:
    """Update the checked-out branch from ``origin`` with a fast-forward only.

    Git refuses when the pull would overwrite uncommitted changes, so the
    user's own work is never lost or stashed.

    Returns:
        A one-line summary.

    Raises:
        PullRequestError: No branch or remote, the branches diverged, or local changes block it.
    """
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if branch == "HEAD":
        raise PullRequestError("Check out a branch first: there is nothing to pull into.")
    if not _remote_kind(root):
        raise PullRequestError("This folder has no 'origin' remote to pull from.")
    before = _git(root, "rev-parse", "--short", "HEAD")
    try:
        _git(root, "fetch", "origin", branch)
    except PullRequestError as exc:
        raise PullRequestError(f"Could not fetch {branch} from origin: {exc}") from exc
    proc = subprocess.run(  # noqa: S603
        safe_git_argv(root, "merge", "--ff-only", "FETCH_HEAD"),
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        if "overwritten" in detail:
            raise PullRequestError(
                "Your uncommitted changes touch files the pull updates. Commit them first, "
                "then pull again."
            )
        if "fast-forward" in detail.lower() or "diverg" in detail.lower():
            raise PullRequestError(
                f"Your {branch} has commits that origin does not, so it cannot fast-forward. "
                "Pull it yourself with git pull, choosing merge or rebase."
            )
        raise PullRequestError(detail or "git merge failed.")
    after = _git(root, "rev-parse", "--short", "HEAD")
    if before == after:
        return f"{branch} is already up to date with origin."
    return f"Pulled origin/{branch}: {before} to {after}."


__all__ = [
    "GitHubSignInError",
    "IssueComments",
    "PullRequestError",
    "folder_info",
    "github_repo",
    "open_pull_request",
    "pull_current_branch",
    "pull_request_state",
]
