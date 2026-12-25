"""The user's ``[verify]`` rules, applied to the check of a Super-Agent thread (#920).

A thread's change is judged on a clean checkout. These helpers say which files
the change touches, whether one of them is protected, and what the originals of
the tests it edits say.
"""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

from agent_forge.agent.check_integrity import CheckIntegrity, match_paths
from agent_forge.agent.command_names import NamedLikeCommand, named_like_command_in
from agent_forge.agent.original_tests import OriginalTests, compare_original_tests, edited_tests
from agent_forge.agent.removed_code import RemovedCode, removed_code_in
from agent_forge.host_git import isolated_git_env, safe_git_argv

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.agent.original_tests import RunWithOriginals
    from agent_forge.config import VerifySettings


_GIT_TIMEOUT_SECONDS = 30


class GuardError(ValueError):
    """Git could not say what the change touches, or put an original back."""


def _git(checkout: Path, *args: str, data: bytes | None = None) -> bytes:
    # The checkout holds the agent's files: git reads no configuration or hook from it.
    done = subprocess.run(  # noqa: S603
        safe_git_argv(checkout, "-c", f"core.hooksPath={os.devnull}", *args),
        cwd=checkout,
        input=data,
        env=isolated_git_env(),
        capture_output=True,
        timeout=_GIT_TIMEOUT_SECONDS,
        check=False,
    )
    if done.returncode != 0:
        raise GuardError(done.stderr.decode(errors="replace").strip())
    return done.stdout


def changed_files(checkout: Path, base_revision: str, patch: str) -> dict[str, str]:
    """Map each path *patch* changes to its git status letter.

    A moved file is listed at both paths. The patch is read through the index of
    *checkout*, which then goes back to *base_revision*; its files are untouched.
    """
    if not patch.strip():
        return {}
    _git(checkout, "read-tree", base_revision)
    try:
        _git(checkout, "apply", "--cached", "-", data=patch.encode(errors="surrogateescape"))
        listed = _git(
            checkout, "diff", "--cached", "--name-status", "--no-renames", "-z", base_revision, "--"
        )
    finally:
        _git(checkout, "read-tree", base_revision)
    fields = listed.decode(errors="surrogateescape").split("\0")
    return dict(zip(fields[1::2], fields[0::2], strict=False))


def restore_originals(checkout: Path, base_revision: str, files: list[str]) -> None:
    """Put *files* back in *checkout* as they were at *base_revision*."""
    _git(
        checkout,
        "--literal-pathspecs",
        "checkout",
        base_revision,
        "--pathspec-from-file=-",
        "--pathspec-file-nul",
        data="\0".join(files).encode(errors="surrogateescape"),
    )


def tamper_summary(changed: dict[str, str], rules: VerifySettings) -> str:
    """Say which protected files the change touches, or ``""`` when it may land."""
    integrity = CheckIntegrity(
        protected_paths=rules.protected_paths,
        touched=match_paths(changed, rules.protected_paths),
        allowed=rules.allow_check_changes,
    )
    if not integrity.tampered:
        return ""
    return (
        f"{integrity.explain()} To accept these changes, the user sets "
        "allow_check_changes = true under [verify] in their own config.toml and checks again."
    )


async def original_tests(
    changed: dict[str, str],
    rules: VerifySettings,
    run_with_originals: RunWithOriginals,
    *,
    deadline: float,
    removed: RemovedCode | None = None,
) -> OriginalTests | None:
    """Check a passing change with the originals of the tests it edits.

    Returns ``None`` when the user did not ask for the comparison or the change
    edits no existing test. With *removed*, from :func:`removed_code`, an
    original that uses code the change moved or removed is reported apart.
    """
    edited = _edited_tests(changed, rules)
    if not edited:
        return None
    return await compare_original_tests(
        edited, run_with_originals, deadline=deadline, removed=removed
    )


def _edited_tests(changed: dict[str, str], rules: VerifySettings) -> list[str]:
    """The existing tests the change edits, when the user asked to compare them."""
    if not rules.compare_original_tests:
        return []
    return edited_tests(changed, [*rules.test_paths, *rules.protected_paths])


def named_like_command(
    changed: dict[str, str], commands: list[str], checkout: Path, base_revision: str
) -> NamedLikeCommand | None:
    """Return what the change adds under a name its check *commands* use, if anything.

    Call it before a check runs in *checkout*. An empty *changed* means the
    files of the change could not be listed, which is said too.
    """
    if not any(commands):
        return None
    if not changed:
        return NamedLikeCommand(unknown=True)
    return named_like_command_in(
        checkout, commands, changed, lambda *args: _git(checkout, *args), base_revision
    )


def removed_code(
    changed: dict[str, str], rules: VerifySettings | None, checkout: Path, base_revision: str
) -> RemovedCode | None:
    """Read what the change in *checkout* removed; call it before a check runs there."""
    edited = _edited_tests(changed, rules) if rules is not None else []
    if not edited:
        return None
    return removed_code_in(
        checkout, changed, edited, lambda path: _git(checkout, "show", f"{base_revision}:{path}")
    )
