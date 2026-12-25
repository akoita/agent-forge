"""The user's ``[verify]`` rules, applied to the check of a Super-Agent thread (#920).

A thread's change is judged on a clean checkout. These helpers say which files
the change touches, whether one of them is protected, and what the originals of
the tests it edits say.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Protocol

from agent_forge.agent.check_integrity import CheckIntegrity, match_paths
from agent_forge.agent.command_names import NamedLikeCommand, named_like_command_in
from agent_forge.agent.original_tests import (
    DEFAULT_TEST_PATHS,
    OriginalTests,
    compare_original_tests,
    edited_tests,
)
from agent_forge.agent.removed_code import RemovedCode, removed_code_in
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


# --- An incident's two steps: a test that fails first, then a fix that keeps the tests (#863) ---

CHECK_MODE_KEY = "check_mode"
"""Ticket metadata: how the ticket's own check decides, when not only by passing."""

TEST_FIRST = "new_tests_fail_first"
"""The change brings new tests that fail on the code as it is, and passes as a whole."""

WAITS_FOR_PERSON = "no_verifier"
"""The ``reason`` of a change that was not judged: it is kept for a person to review."""

TEST_FILE_NAMES: tuple[str, ...] = tuple(name for name in DEFAULT_TEST_PATHS if "*" in name)
"""File names that mark a test. A folder name is not one: a file is not a test
because of where it is."""

_CANNOT_START = (126, 127)
"""Exit codes of a command that was not found or could not be run."""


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
    return TEST_FIRST if metadata.get(CHECK_MODE_KEY) == TEST_FIRST else ""


def carried_check(metadata: Mapping[str, object]) -> dict[str, object]:
    """Return the keys a thread started again from this one must keep.

    A retry or a follow-up is a new ticket. Without these keys it would be
    checked as an ordinary one.
    """
    return {CHECK_MODE_KEY: TEST_FIRST} if check_mode(metadata) else {}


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
        f"This change edits or deletes existing tests: {', '.join(sorted(edited))}. "
        "The fix of an incident may add tests, and must leave the existing ones as they are."
    )


def _is_test_name(path: str, rules: VerifySettings | None) -> bool:
    name = PurePosixPath(path).name
    if any(fnmatchcase(name, pattern) for pattern in TEST_FILE_NAMES):
        return True
    for pattern in rules.test_paths if rules else []:
        last = pattern.rstrip("/").rsplit("/", 1)[-1]
        # Only a pattern that ends in a file-name pattern counts, not a folder.
        if "*" in last and fnmatchcase(name, last) and match_paths([path], [pattern]):
            return True
    return False


def new_tests(changed: dict[str, str], rules: VerifySettings | None) -> list[str]:
    """Return the test files the change adds: added files with a test file name."""
    return sorted(
        path for path, status in changed.items() if status == "A" and _is_test_name(path, rules)
    )


def support_additions(
    changed: dict[str, str], tests: list[str], rules: VerifySettings | None
) -> list[str]:
    """Return the files the change adds among the tests that are not new tests.

    Such a file sits in a tests folder, or a folder named like a test, without
    a test file name: the tests may load it without naming it.
    """
    added = [path for path, status in changed.items() if status == "A" and path not in tests]
    return match_paths(added, [*DEFAULT_TEST_PATHS, *(rules.test_paths if rules else [])])


def named_additions(
    texts: Mapping[str, str], changed: dict[str, str], tests: list[str]
) -> list[str]:
    """Return the other files the change adds that one of its new tests names.

    A file is named by its path, with or without its extension, by the same
    path written with dots, or by its bare name as a whole word.
    """
    named: list[str] = []
    for path, status in sorted(changed.items()):
        if status != "A" or path in tests:
            continue
        pure = PurePosixPath(path)
        bare = str(pure.with_suffix(""))
        word = re.compile(rf"(?<![\w]){re.escape(pure.stem)}(?![\w])")
        spellings = (path, bare, bare.replace("/", "."))
        if any(any(s in text for s in spellings) or word.search(text) for text in texts.values()):
            named.append(path)
    return named


async def new_tests_fail_first(
    changed: dict[str, str],
    rules: VerifySettings | None,
    texts: Mapping[str, str],
    run_base: Callable[[], Awaitable[_Ran]],
    run_with_tests: Callable[[list[str]], Awaitable[_Ran]],
    *,
    timed_out_reason: str,
) -> GuardVerdict:
    """Decide whether a change's new tests show a fault that the code has now.

    The verdict passes when the change adds at least one test file, the check
    passes on the code as it is, and it runs to its end and fails once only
    the new test files are added. Both runs start from a checkout of their own.
    The caller then runs the check on the whole change.

    A run stopped at its time limit, or one that could not start, says nothing.
    A change whose new tests name another file it adds, or that adds a file
    among the tests that is not a test by its name, is not judged: it waits
    for a person.

    Args:
        changed: Each path the change touches, with its git status letter.
        rules: The user's ``[verify]`` settings, for their extra test patterns.
        texts: The text of each new test file, by path.
        run_base: Runs the check on the code without the change.
        run_with_tests: Runs it on that code with only the given new files added.
        timed_out_reason: The ``reason`` a run stopped at its limit carries.
    """
    tests = new_tests(changed, rules)
    if not tests:
        return GuardVerdict(
            False,
            "This change adds no test. Add a test file that fails because of the incident, "
            "named as this project names its tests (for example test_*, *_test.*, *.test.*), "
            "or add the project's own pattern to test_paths under [verify] in the settings.",
            "check_failed",
        )
    listed = ", ".join(tests)
    support = support_additions(changed, tests, rules)
    if support:
        return GuardVerdict(
            False,
            f"New tests: {listed}. Not checked: this change also adds files among the tests "
            f"that are not tests by their name ({', '.join(support)}). "
            "Review the diff before you merge it.",
            WAITS_FOR_PERSON,
        )
    named = named_additions(texts, changed, tests)
    if named:
        return GuardVerdict(
            False,
            f"New tests: {listed}. Not checked: they name files that this change also adds "
            f"({', '.join(named)}), so they cannot be run on the code as it is. "
            "Review the diff before you merge it.",
            WAITS_FOR_PERSON,
        )
    before = await run_base()
    if before.reason == timed_out_reason:
        return GuardVerdict(
            False, "The check did not finish on the code as it is.", timed_out_reason
        )
    if not before.passed:
        return GuardVerdict(
            False,
            "The check already fails on the code as it is, so a new test cannot show the "
            "incident. Fix the check first.",
            "verification_error",
            before.exit_code,
            before.stdout,
            before.stderr,
        )
    alone = await run_with_tests(tests)
    if alone.reason == timed_out_reason:
        return GuardVerdict(
            False,
            f"New tests: {listed}. The check did not finish with them on the code as it is, "
            "so they were not shown to fail.",
            timed_out_reason,
        )
    if alone.exit_code in _CANNOT_START:
        return GuardVerdict(
            False,
            f"New tests: {listed}. The check could not start with them on the code as it is "
            f"(exit {alone.exit_code}), so they were not shown to fail.",
            "verification_error",
            alone.exit_code,
            alone.stdout,
            alone.stderr,
        )
    if alone.passed:
        return GuardVerdict(
            False,
            f"New tests: {listed}. The check still passes with them on the code as it is, so "
            "they do not show the incident. Make a test fail for the reason the incident "
            "describes.",
            "check_failed",
            alone.exit_code,
            alone.stdout,
            alone.stderr,
        )
    return GuardVerdict(
        True, f"New tests, which fail on the code as it is: {listed}", "verified", alone.exit_code
    )
