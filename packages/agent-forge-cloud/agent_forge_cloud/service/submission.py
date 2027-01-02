"""Send a repository's last commit to a server as a coding task, and read the result."""

from __future__ import annotations

import asyncio
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_forge.host_git import isolated_git_env, safe_git_argv
from agent_forge_cloud.service.client import HostedServiceClientError
from agent_forge_cloud.service.models import (
    ClientRef,
    ProfileRef,
    RunRequest,
    SourceRef,
    TaskRef,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_forge_cloud.service.client import HostedServiceClient


class SubmissionError(RuntimeError):
    """The repository cannot be sent, or the result cannot be applied."""


@dataclass(frozen=True)
class SubmittedTask:
    """A verified result brought back from the server."""

    run_id: str
    summary: str
    patch: bytes
    files: list[str]


def _git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    env = isolated_git_env()
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv
            safe_git_argv(repo, *args, env=env),
            cwd=repo,
            env=env,
            input=data,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        msg = f"cannot run git in {repo}: {exc}"
        raise SubmissionError(msg) from exc
    if done.returncode != 0:
        detail = done.stderr.decode(errors="replace").strip()
        msg = f"git {args[0]} failed in {repo}: {detail}"
        raise SubmissionError(msg)
    return done.stdout


def _top(repo: Path) -> Path:
    from pathlib import Path

    return Path(_git(repo, "rev-parse", "--show-toplevel").decode().rstrip("\n"))


def pack_last_commit(repo: Path) -> bytes:
    """Return the last commit's files as a ``tar.gz``, without history or ignored files."""
    try:
        return _git(_top(repo), "archive", "--format=tar.gz", "HEAD")
    except SubmissionError as exc:
        msg = f"{repo} must be a Git repository with at least one commit. {exc}"
        raise SubmissionError(msg) from exc


def has_uncommitted_changes(repo: Path) -> bool:
    """Whether *repo* has work that :func:`pack_last_commit` leaves out."""
    return bool(_git(repo, "status", "--porcelain"))


def apply_to(repo: Path, patch: bytes) -> None:
    """Apply *patch* to the files of *repo*; all of it or none of it."""
    _git(_top(repo), "apply", "-", data=patch)


async def run_coding_task(
    client: HostedServiceClient,
    *,
    archive: bytes,
    instruction: str,
    verify_command: str,
    profile: str,
    request_id: str,
    on_status: Callable[[str, str], None] = lambda _run_id, _status: None,
    poll_seconds: float = 1.0,
) -> SubmittedTask:
    """Upload *archive*, run the task on it and wait for the verified patch.

    The server's own limits end a run, so this waits as long as the run lives.

    Raises:
        HostedServiceClientError: The server refused the run, or the run failed.
    """
    source = await client.upload_source(archive)
    status = await client.submit_run(
        RunRequest(
            schema_version="agent-forge-run-request-v1",
            client=ClientRef(name="agent-forge-submit", request_id=request_id),
            profile=ProfileRef(id=profile),
            task=TaskRef(instruction=instruction, verify_command=verify_command),
            source=SourceRef(kind="upload", uri=source.uri),
        )
    )
    run_id = status.run_id
    last = ""
    while True:
        if status.status != last:
            last = status.status
            on_status(run_id, last)
        if last in {"completed", "failed", "cancelled"}:
            break
        await asyncio.sleep(poll_seconds)
        status = await client.get_status(run_id)
    if last != "completed":
        raise HostedServiceClientError(
            status_code=409,
            code=status.error.code if status.error else None,
            message=status.error.message if status.error else f"run {run_id} was {last}",
        )
    report = (await client.get_report(run_id)).model_dump()
    receipt = await client.get_receipt(run_id)
    return SubmittedTask(
        run_id=run_id,
        summary=str(report.get("summary", "")),
        patch=str(report.get("patch", "")).encode("utf-8", errors="surrogateescape"),
        files=[item.path for item in receipt.files],
    )
