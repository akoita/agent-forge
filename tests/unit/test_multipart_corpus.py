"""The multi-part tasks are well formed: the known-good fix passes, the start fails (#301)."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from agent_forge.eval.multipart_corpus import MULTIPART_TASKS

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.eval.corpus import BenchmarkTask


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _passes(root: Path) -> bool:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        cwd=root,
        capture_output=True,
        timeout=60,
        check=False,
    )
    return proc.returncode == 0


@pytest.mark.parametrize("task", MULTIPART_TASKS, ids=lambda t: t.id)
def test_known_good_passes_hidden_tests(task: BenchmarkTask, tmp_path: Path) -> None:
    _write(tmp_path, {**task.files, **task.tests, **task.hidden_tests, **task.known_good_files})
    assert _passes(tmp_path)


@pytest.mark.parametrize("task", MULTIPART_TASKS, ids=lambda t: t.id)
def test_starting_code_fails_hidden_tests(task: BenchmarkTask, tmp_path: Path) -> None:
    _write(tmp_path, {**task.files, **task.tests, **task.hidden_tests})
    assert not _passes(tmp_path)


def test_ids_are_unique() -> None:
    ids = [task.id for task in MULTIPART_TASKS]
    assert len(ids) == len(set(ids)) == 3
