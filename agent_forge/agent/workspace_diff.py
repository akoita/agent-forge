"""Diff rendering for interactive chat sessions."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

from agent_forge.host_git import safe_git_argv
from agent_forge.host_programs import find_program

if TYPE_CHECKING:
    from pathlib import Path


def _run_git(
    repo_path: Path,
    args: list[str],
    *,
    timeout: int = 15,
) -> subprocess.CompletedProcess[str] | None:
    git_exe = find_program("git")
    if git_exe is None:
        return None
    return subprocess.run(  # noqa: S603
        [git_exe, *safe_git_argv(repo_path, *args)[1:]],
        cwd=repo_path,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _is_git_repo(repo_path: Path) -> bool:
    res = _run_git(repo_path, ["rev-parse", "--is-inside-work-tree"])
    return res is not None and res.returncode == 0 and res.stdout.strip() == "true"


def render_workspace_diff(
    repo_path: Path,
    *,
    stat_only: bool = False,
    max_chars: int = 12_000,
) -> dict[str, Any]:
    """Inspect uncommitted Git changes in *repo_path* for interactive ``/diff`` output."""
    if not _is_git_repo(repo_path):
        return {
            "is_git_repo": False,
            "clean": True,
            "status_lines": [],
            "diff_text": "",
            "truncated": False,
            "output": "Workspace is not a Git repository; /diff requires Git.",
        }

    status_res = _run_git(repo_path, ["status", "--short"])
    status_lines = [
        line for line in (status_res.stdout.splitlines() if status_res else []) if line.strip()
    ]
    has_head = (
        head_res := _run_git(repo_path, ["rev-parse", "--verify", "HEAD"])
    ) is not None and head_res.returncode == 0
    diff_args = ["diff", "--stat"] if stat_only else ["diff"]
    if has_head:
        diff_args.append("HEAD")
    diff_res = _run_git(repo_path, diff_args)
    raw_diff = diff_res.stdout.strip() if diff_res else ""

    truncated = False
    if len(raw_diff) > max_chars:
        raw_diff = raw_diff[:max_chars].rstrip() + "\n... (diff truncated)"
        truncated = True

    if not status_lines and not raw_diff:
        return {
            "is_git_repo": True,
            "clean": True,
            "status_lines": [],
            "diff_text": "",
            "truncated": False,
            "output": "Workspace is clean (no uncommitted changes).",
        }

    sections: list[str] = []
    if status_lines:
        sections.append("Status:\n" + "\n".join(f"  {line}" for line in status_lines))
    if raw_diff:
        sections.append(raw_diff)
    return {
        "is_git_repo": True,
        "clean": False,
        "status_lines": status_lines,
        "diff_text": raw_diff,
        "truncated": truncated,
        "output": "\n\n".join(sections),
    }
