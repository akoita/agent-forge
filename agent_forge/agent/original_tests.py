"""Do the tests an agent edited still pass as they were before the edit?

When a change that passes its check also edits or deletes existing tests, the
check runs again with those files as they were at the base revision. A test
that passes only in its edited form is reported for a person to judge: it may
be weaker, or the task may have changed what the code should do (#828).

An original that fails because the change moved or removed the code it uses
says nothing about the change. It is reported apart, as outdated (#973).
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agent_forge.agent.check_integrity import match_paths
from agent_forge.llm.errors import SandboxError
from agent_forge.sandbox.output_stream import TIMEOUT_EXIT_CODE

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_forge.agent.removed_code import RemovedCode
    from agent_forge.sandbox.base import ExecResult

DEFAULT_TEST_PATHS: tuple[str, ...] = (
    "test",
    "tests",
    "__tests__",
    "__snapshots__",
    "test_*",
    "*_test.*",
    "*.test.*",
    "*_spec.*",
    "*.spec.*",
    "*Test.*",
    "*Tests.*",
)
"""Names that mark a test in most projects; ``verify.test_paths`` adds to them."""

MAX_SINGLE_RUNS = 10
"""With more edited tests than this, they are only checked together."""
_KEPT_OUTPUT_CHARS = 4000

PASSED = "passed"
FAILED = "failed"
OUTDATED = "outdated"
CUT_SHORT = "cut_short"
ERROR = "error"

# What preparing a checkout or running a check in a sandbox may raise.
CHECK_ERRORS = (ValueError, OSError, RuntimeError, SandboxError, subprocess.TimeoutExpired)


@dataclass
class OriginalTests:
    """What the original versions of the edited tests say about the change."""

    files: list[str] = field(default_factory=list)
    """Tests that existed before and that the change edits or deletes."""
    status: str = PASSED
    """``passed``, ``failed``, ``outdated`` (no original fails for another reason than
    moved or removed code), ``cut_short`` (out of time) or ``error`` (could not run)."""
    exit_code: int | None = None
    """How the check ended with all of the originals back in place."""
    failing: list[str] = field(default_factory=list)
    """Files whose original fails on the changed code, while the edited one passes."""
    outdated: dict[str, str] = field(default_factory=dict)
    """Files whose original cannot run on the changed code, each with the moved or
    removed code it uses. They are not in ``failing``."""
    complete: bool = True
    """False when the files in ``failing`` were not all checked one by one."""
    output: str = ""
    """The end of the failing check's output, or why it could not run."""

    @classmethod
    def from_record(cls, record: Any) -> OriginalTests | None:
        """Read a saved record; ``None`` when no comparison ran, as in older reports."""
        if isinstance(record, cls):
            return record
        if not isinstance(record, dict):
            return None
        exit_code = record.get("exit_code")
        return cls(
            files=[str(item) for item in record.get("files") or []],
            status=str(record.get("status") or PASSED),
            exit_code=exit_code if isinstance(exit_code, int) else None,
            failing=[str(item) for item in record.get("failing") or []],
            outdated={str(k): str(v) for k, v in (record.get("outdated") or {}).items()},
            complete=bool(record.get("complete", True)),
            output=str(record.get("output") or ""),
        )

    def summary(self) -> str:
        """One line for a person deciding whether to accept the change."""
        if self.status == PASSED:
            return "pass too"
        if self.status == CUT_SHORT:
            return "not checked: no time left before the check's limit"
        if self.status == ERROR:
            return "not checked: " + (self.output or "could not run")
        apart = ""
        if self.outdated:
            listed = ", ".join(f"{path} ({why})" for path, why in self.outdated.items())
            apart = f"cannot judge, they use code this change moved or removed: {listed}"
        if self.status == OUTDATED:
            return apart
        named = ", ".join(self.failing)
        if self.complete:
            said = f"FAIL, only the edited versions pass: {named}"
        else:
            said = f"FAIL, at least one of these passes only as edited: {named}"
        return f"{said}. Others {apart}" if apart else said


def edited_tests(statuses: dict[str, str], extra_patterns: Iterable[str]) -> list[str]:
    """Return the existing tests among changed files, given each file's git *statuses*."""
    existing = [path for path, status in statuses.items() if status != "A"]
    return match_paths(existing, [*DEFAULT_TEST_PATHS, *extra_patterns])


RunWithOriginals = Callable[[list[str], int], Awaitable["ExecResult"]]
"""Runs the check on a fresh checkout of the change with the given files put
back, for at most the given number of seconds."""


async def compare_original_tests(
    files: list[str],
    run_with_originals: RunWithOriginals,
    *,
    deadline: float,
    removed: RemovedCode | None = None,
) -> OriginalTests:
    """Check the change with the originals of *files*, then find which of them fail.

    Args:
        files: Edited or deleted tests, from :func:`edited_tests`.
        run_with_originals: Runs the check with some originals back in place.
        deadline: ``time.monotonic()`` value past which nothing may run.
        removed: What the change removed. With it, an original that fails naming
            that code is reported as outdated, not as failing.
    """
    try:
        together = await _run_until(deadline, run_with_originals, files)
    except CHECK_ERRORS as exc:
        # The change already passed its check; say that this part is missing.
        return OriginalTests(files, status=ERROR, complete=False, output=str(exc))
    if together is None:
        return OriginalTests(files, status=CUT_SHORT, complete=False)
    if together.exit_code == 0:
        return OriginalTests(files, exit_code=0)
    output = together.stdout + together.stderr

    def _outdated(printed: dict[str, str]) -> dict[str, str]:
        if removed is None:
            return {}
        found = {path: removed.explain(path, text) for path, text in printed.items()}
        return {path: why for path, why in found.items() if why}

    alone = {files[0]: output} if len(files) == 1 else None
    alone = alone or await _failing_alone(files, run_with_originals, deadline)
    outdated = _outdated(alone or {})
    if not alone:
        # No run of their own, or none fails alone: judge each by the run of all,
        # then single out the ones it does not explain.
        outdated = _outdated(dict.fromkeys(files, output))
        rest = [path for path in files if path not in outdated]
        alone = await _failing_alone(rest, run_with_originals, deadline) if outdated else None
        outdated |= _outdated(alone or {})
    failing = [path for path in (files if alone is None else alone) if path not in outdated]
    return OriginalTests(
        files,
        status=FAILED if failing else OUTDATED,
        exit_code=together.exit_code,
        failing=failing,
        outdated=outdated,
        complete=alone is not None or not failing,
        output=output[-_KEPT_OUTPUT_CHARS:],
    )


async def _run_until(deadline: float, run: RunWithOriginals, files: list[str]) -> ExecResult | None:
    """The check's result, or ``None`` when time ran out."""
    began = time.monotonic()
    limit = int(deadline - began)
    if limit < 1:
        return None
    result = await run(files, limit)
    timed_out = result.exit_code == TIMEOUT_EXIT_CODE and time.monotonic() - began >= limit
    return None if timed_out else result


async def _failing_alone(
    files: list[str], run: RunWithOriginals, deadline: float
) -> dict[str, str] | None:
    """What each of *files* prints when it fails with only its own original back.

    ``None`` when that is unknown: too many files, no time left, or a run broke.
    """
    if len(files) > MAX_SINGLE_RUNS:
        return None
    failing: dict[str, str] = {}
    for path in files:
        try:
            alone = await _run_until(deadline, run, [path])
        except CHECK_ERRORS:
            return None
        if alone is None:
            return None
        if alone.exit_code != 0:
            failing[path] = alone.stdout + alone.stderr
    return failing
