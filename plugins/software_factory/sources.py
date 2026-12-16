"""Read sourced facts from a Git repository at the base revision and with the patch.

Each source names a file and an RFC 6901 JSON Pointer into it. JSON and TOML
files are read with the standard library. The baseline value comes from the
candidate's base revision and the proposed value from that revision with the
candidate patch applied to a temporary index. The working tree is never read
or changed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from plugins.software_factory.impact import same_fact

if TYPE_CHECKING:
    from plugins.software_factory.inputs import Fact, FactSource, PilotInputs

_GIT_TIMEOUT_SECONDS = 60


class SourceError(ValueError):
    """The repository cannot be read, or a declared value contradicts it."""


@dataclass(frozen=True)
class _Value:
    value: Fact


@dataclass(frozen=True)
class _Absent:
    note: str


@dataclass(frozen=True)
class _Unavailable:
    note: str


_Side = _Value | _Absent | _Unavailable


@dataclass(frozen=True)
class SourcedFacts:
    """Inputs with sourced facts filled in, and what could not be read.

    Attributes:
        inputs: The inputs with repository values in ``baseline`` and ``proposed``.
        unavailable: Fact IDs whose value could not be read, with the reason.
        notes: Fact IDs absent on one side, with where they were looked for.
    """

    inputs: PilotInputs
    unavailable: dict[str, str] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)


class _Git:
    def __init__(self, repo: Path) -> None:
        git = shutil.which("git")
        if git is None:
            msg = "git is not installed"
            raise SourceError(msg)
        self._git = git
        self._repo = repo

    def run(
        self, *args: str, stdin: bytes | None = None, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(  # noqa: S603 - fixed git binary, arguments are a list
            [self._git, "-C", str(self._repo), *args],
            input=stdin,
            capture_output=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
            env=env,
        )


def _decode_pointer(pointer: str) -> list[str]:
    if not pointer:
        return []
    return [token.replace("~1", "/").replace("~0", "~") for token in pointer[1:].split("/")]


def _parse(path: str, data: bytes) -> object:
    text = data.decode("utf-8")
    if path.endswith(".toml"):
        return tomllib.loads(text)
    return json.loads(text)


def _select(source: FactSource, data: bytes | None, where: str) -> _Side:
    if data is None:
        return _Absent(f"{source.path} does not exist at {where}")
    try:
        document = _parse(source.path, data)
    except (UnicodeDecodeError, ValueError) as exc:
        return _Unavailable(f"{source.path} at {where} is not valid JSON or TOML: {exc}")
    node: object = document
    for token in _decode_pointer(source.pointer):
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return _Absent(f"{source.pointer!r} does not exist in {source.path} at {where}")
    if node is not None and not isinstance(node, str | int | bool):
        kind = type(node).__name__
        return _Unavailable(f"{source.pointer!r} in {source.path} at {where} is a {kind}")
    return _Value(node)


def _read_base(git: _Git, revision: str, path: str) -> bytes | None:
    result = git.run("cat-file", "blob", f"{revision}:{path}")
    return result.stdout if result.returncode == 0 else None


def _read_proposed(
    git: _Git, revision: str, patch: bytes, paths: list[str]
) -> dict[str, bytes | None] | str:
    """Apply the patch to a temporary index and read each path, or return why not."""
    with tempfile.TemporaryDirectory(prefix="software-factory-") as scratch:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(scratch) / "index")}
        read_tree = git.run("read-tree", revision, env=env)
        if read_tree.returncode != 0:
            return f"cannot read {revision}: {read_tree.stderr.decode(errors='replace').strip()}"
        applied = git.run("apply", "--cached", "-", stdin=patch, env=env)
        if applied.returncode != 0:
            reason = applied.stderr.decode(errors="replace").strip()
            return f"the candidate patch does not apply to {revision}: {reason}"
        contents: dict[str, bytes | None] = {}
        for path in paths:
            shown = git.run("show", f":{path}", env=env)
            contents[path] = shown.stdout if shown.returncode == 0 else None
        return contents


def _check_declared(fact_id: str, label: str, declared: dict[str, Fact], side: _Side) -> None:
    if fact_id not in declared or isinstance(side, _Unavailable):
        return
    if isinstance(side, _Value) and same_fact(declared[fact_id], side.value):
        return
    found = repr(side.value) if isinstance(side, _Value) else "no value"
    msg = (
        f"fact {fact_id}: declared {label} value {declared[fact_id]!r} "
        f"but the repository has {found}"
    )
    raise SourceError(msg)


def resolve_sources(inputs: PilotInputs, repo: Path) -> SourcedFacts:
    """Read every sourced fact from ``repo`` and merge it into the inputs.

    Args:
        inputs: Validated pilot inputs. Facts without a source keep their
            declared values.
        repo: A Git repository that contains ``candidate.base_revision``.

    Returns:
        The merged inputs, plus the facts that could not be read and notes
        for facts absent on one side.

    Raises:
        SourceError: ``repo`` is not a Git repository, the base revision is
            missing, or a declared value differs from the repository.
    """
    if not inputs.fact_sources:
        return SourcedFacts(inputs)
    git = _Git(repo)
    revision = inputs.candidate.base_revision
    if git.run("cat-file", "-e", f"{revision}^{{commit}}").returncode != 0:
        msg = f"{repo}: base revision {revision} is not a commit in this repository"
        raise SourceError(msg)

    sources = sorted(inputs.fact_sources, key=lambda s: s.id)
    paths = sorted({s.path for s in sources})
    base_files = {path: _read_base(git, revision, path) for path in paths}
    proposed_files = _read_proposed(git, revision, inputs.candidate.patch_bytes, paths)

    baseline, proposed = dict(inputs.baseline), dict(inputs.proposed)
    unavailable: dict[str, str] = {}
    notes: dict[str, str] = {}
    for source in sources:
        old = _select(source, base_files[source.path], "the base revision")
        if isinstance(proposed_files, str):
            new: _Side = _Unavailable(proposed_files)
        else:
            new = _select(source, proposed_files[source.path], "the proposed revision")
        _check_declared(source.id, "baseline", inputs.baseline, old)
        _check_declared(source.id, "proposed", inputs.proposed, new)

        baseline.pop(source.id, None)
        proposed.pop(source.id, None)
        problems = [side.note for side in (old, new) if isinstance(side, _Unavailable)]
        if isinstance(old, _Absent) and isinstance(new, _Absent):
            problems = [old.note, new.note]
        if problems:
            unavailable[source.id] = "; ".join(dict.fromkeys(problems))
            continue
        if isinstance(old, _Value):
            baseline[source.id] = old.value
        if isinstance(new, _Value):
            proposed[source.id] = new.value
        absent = [side.note for side in (old, new) if isinstance(side, _Absent)]
        if absent:
            notes[source.id] = absent[0]

    merged = inputs.model_copy(update={"baseline": baseline, "proposed": proposed})
    return SourcedFacts(merged, unavailable, notes)
