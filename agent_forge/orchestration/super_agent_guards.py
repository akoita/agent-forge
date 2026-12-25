"""The user's ``[verify]`` rules, applied to the check of a Super-Agent thread (#920).

A thread's change is judged on a clean checkout. These helpers say which files
the change touches, whether one of them is protected, and what the originals of
the tests it edits say.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from agent_forge.agent.check_integrity import CheckIntegrity, match_paths
from agent_forge.agent.original_tests import (
    DEFAULT_TEST_PATHS,
    OriginalTests,
    compare_original_tests,
    edited_tests,
)
from agent_forge.host_git import isolated_git_env, safe_git_argv

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping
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
) -> OriginalTests | None:
    """Check a passing change with the originals of the tests it edits.

    Returns ``None`` when the user did not ask for the comparison or the change
    edits no existing test.
    """
    if not rules.compare_original_tests:
        return None
    edited = edited_tests(changed, [*rules.test_paths, *rules.protected_paths])
    if not edited:
        return None
    return await compare_original_tests(edited, run_with_originals, deadline=deadline)


# --- An incident's two steps: a test that fails first, then a fix that keeps the tests (#863) ---

CHECK_MODE_KEY = "check_mode"
"""Ticket metadata: how the ticket's own check decides, when not by passing."""

MUST_FAIL_FIRST = "must_fail_first"
"""The change only adds tests, and the check fails with them and passes without."""

KEEP_TESTS = "keep_tests"
"""The change may add tests, but may not edit or delete an existing one."""


@dataclass(frozen=True)
class GuardVerdict:
    """What a check mode decided about a change."""

    passed: bool
    summary: str
    reason: str
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""


class _Ran(Protocol):
    """What one run of the check says."""

    @property
    def passed(self) -> bool: ...
    @property
    def reason(self) -> str: ...
    @property
    def exit_code(self) -> int | None: ...
    @property
    def stdout(self) -> str: ...
    @property
    def stderr(self) -> str: ...


def check_mode(metadata: Mapping[str, object]) -> str:
    """Return the check mode a ticket's *metadata* asks for, or ``""``."""
    mode = metadata.get(CHECK_MODE_KEY)
    return mode if mode in (MUST_FAIL_FIRST, KEEP_TESTS) else ""


def _test_patterns(rules: VerifySettings | None) -> list[str]:
    return [*DEFAULT_TEST_PATHS, *(rules.test_paths if rules else [])]


def edited_existing_tests(changed: dict[str, str], rules: VerifySettings | None) -> str:
    """Say which existing tests the change edits or deletes, or ``""`` when it keeps them.

    The user's ``allow_check_changes`` accepts such a change, as it does for protected files.
    """
    if rules is not None and rules.allow_check_changes:
        return ""
    edited = edited_tests(changed, rules.test_paths if rules else [])
    if not edited:
        return ""
    return (
        f"This fix changes existing tests: {', '.join(sorted(edited))}. The fix of an incident "
        "must make the failing test pass without editing or deleting a test. It may add tests."
    )


def not_only_new_tests(changed: dict[str, str], rules: VerifySettings | None) -> str:
    """Say why the change is not "new test files only", or ``""`` when it is."""
    if not changed:
        return "No test was added. Add a test that fails because of the incident."
    not_added = sorted(path for path, status in changed.items() if status != "A")
    if not_added:
        return (
            f"This step may only add test files, and it changes {', '.join(not_added)}. "
            "Leave the code as it is: the next step fixes it."
        )
    tests = set(match_paths(changed, _test_patterns(rules)))
    other = sorted(set(changed) - tests)
    if other:
        return (
            f"This step may only add test files, and these are not tests: {', '.join(other)}. "
            "Put the test where this project keeps its tests."
        )
    return ""


async def must_fail_first(
    changed: dict[str, str],
    rules: VerifySettings | None,
    run_base: Callable[[], Awaitable[_Ran]],
    run_change: Callable[[], Awaitable[_Ran]],
    *,
    timed_out_reason: str,
) -> GuardVerdict:
    """Decide whether a change is a test that shows a fault the code has now.

    It passes when the change only adds test files, the check passes without
    them and fails with them. A check stopped at its time limit says nothing.
    A test that cannot load also "fails": the fix step catches it, because no
    fix makes it pass.

    Args:
        changed: Each path the change touches, with its git status letter.
        rules: The user's ``[verify]`` settings, for their extra test paths.
        run_base: Runs the check on the code without the change.
        run_change: Runs the check on the code with the change.
        timed_out_reason: The ``reason`` a run stopped at its limit carries.
    """
    why = not_only_new_tests(changed, rules)
    if why:
        return GuardVerdict(False, why, "check_failed")
    before = await run_base()
    if before.reason == timed_out_reason:
        return GuardVerdict(
            False, "The check did not finish on the code as it is.", timed_out_reason
        )
    if not before.passed:
        return GuardVerdict(
            False,
            "The check already fails without the new test, so it cannot show the incident. "
            "Fix the check first.",
            "verification_error",
            before.exit_code,
            before.stdout,
            before.stderr,
        )
    after = await run_change()
    if after.reason == timed_out_reason:
        return GuardVerdict(False, "The check did not finish with the new test.", timed_out_reason)
    added = ", ".join(sorted(changed))
    if after.passed:
        return GuardVerdict(
            False,
            f"The check still passes with the new test ({added}), so the test does not show "
            "the incident. Make it fail for the reason the incident describes.",
            "check_failed",
            after.exit_code,
            after.stdout,
            after.stderr,
        )
    return GuardVerdict(
        True,
        f"The new test fails on the code as it is, and the check passed without it: {added}",
        "verified",
        after.exit_code,
        after.stdout,
        after.stderr,
    )
