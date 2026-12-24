"""The terminal's ``/apply``: arguments and wording only."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from agent_forge.orchestration.worktree import IntegrationResult


def parse_apply_args(
    args: list[str],
) -> tuple[str | None, Literal["merge", "rebase"], str | None]:
    """Return the branch, the strategy and, when the arguments are wrong, a usage error."""
    usage = "Usage: /apply <branch> [--strategy merge|rebase]"
    branch: str | None = None
    strategy: Literal["merge", "rebase"] = "merge"
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--strategy":
            if idx + 1 >= len(args):
                return None, strategy, usage
            raw_strat = args[idx + 1].strip().lower()
            if raw_strat not in {"merge", "rebase"}:
                return None, strategy, f"Invalid strategy '{raw_strat}'. {usage}"
            strategy = "rebase" if raw_strat == "rebase" else "merge"
            idx += 2
            continue
        if tok == "--rebase":
            strategy = "rebase"
            idx += 1
            continue
        if tok.startswith("-"):
            return None, strategy, f"Unknown flag '{tok}'. {usage}"
        if branch is not None:
            return None, strategy, usage
        branch = tok
        idx += 1
    if branch is None:
        return None, strategy, usage
    return branch, strategy, None


def format_apply_result(res: IntegrationResult) -> str:
    """Say in one line how the integration went."""
    if res.status == "merged":
        rev = res.merged_revision[:8] if res.merged_revision else "HEAD"
        return f"Applied '{res.branch}' onto '{res.target_branch}' via {res.strategy} ({rev})."
    if res.status == "no_changes":
        return f"No unmerged changes on '{res.branch}'; cleaned up branch."
    if res.status == "conflict":
        files = ", ".join(res.conflicted_files) if res.conflicted_files else "unknown files"
        return f"Apply conflict on '{res.branch}' ({files}); integration aborted cleanly."
    return f"Apply failed for '{res.branch}': {res.detail or res.status}"
