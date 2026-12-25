"""Run the checks a person approved, in the form they approved them.

A *change spec* is a Markdown record with a goal, non-goals and acceptance
checks. Its owner approves it by recording a digest of those sections, and the
SHA-256 of every file that decides a check sits inside them. This module reads
such a record, refuses it when anything differs from what was approved, and
keeps the approved bytes for the verifier (#836).

The record's format is defined by agent-toolkit's ``product-file`` skill
(``references/record-format.md``); only what a run needs is read here.
"""

from __future__ import annotations

import base64
import hashlib
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping

    from agent_forge.agent.verification import VerificationResult
    from agent_forge.sandbox.base import ExecResult

FROZEN_SECTIONS = ("Goal", "Non-goals", "Acceptance checks", "Check files")
"""Sections the approval covers, in digest order."""
MAX_FROZEN_BYTES = 5 * 1024 * 1024
"""Largest total size of a spec's check files."""

_HEADER_LINE = re.compile(r"^([A-Za-z0-9_-]+):\s*(.*)$")
_HEADING = re.compile(r"^##\s+(.+?)\s*$")
_FENCE = re.compile(r"^(```|~~~)")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_KEPT_OUTPUT_CHARS = 4000


class SpecError(ValueError):
    """A spec cannot be used as approved; the message says why."""


@dataclass(frozen=True)
class SpecCheck:
    """One acceptance check of a spec."""

    id: str
    requirement: str
    """What must be true, in the owner's words."""
    command: str = ""
    """Command that decides it, run from the repository root; empty for a check by hand."""
    by_hand: str = ""
    """Who looks at what, when no command decides."""


@dataclass(frozen=True)
class FrozenFile:
    """A file that decides a check, as the owner approved it."""

    content: bytes = field(repr=False)
    executable: bool = False


@dataclass(frozen=True)
class FrozenSpec:
    """An approved change spec and the exact files its checks rely on."""

    title: str
    digest: str
    goal: str
    non_goals: str
    checks: tuple[SpecCheck, ...]
    files: Mapping[str, FrozenFile] = field(default_factory=dict)

    @property
    def commands(self) -> list[SpecCheck]:
        """The checks a command decides."""
        return [check for check in self.checks if check.command]

    def to_record(self) -> dict[str, Any]:
        """Return plain data that keeps the approved bytes, for a resumed run."""
        return {
            "title": self.title,
            "digest": self.digest,
            "goal": self.goal,
            "non_goals": self.non_goals,
            "checks": [vars(check).copy() for check in self.checks],
            "files": {
                path: {
                    "content": base64.b64encode(item.content).decode(),
                    "executable": item.executable,
                }
                for path, item in self.files.items()
            },
        }

    @classmethod
    def from_record(cls, record: Any) -> FrozenSpec | None:
        """Read :meth:`to_record` data; ``None`` when a run has no spec."""
        if record is None or isinstance(record, cls):
            return record
        return cls(
            title=record["title"],
            digest=record["digest"],
            goal=record["goal"],
            non_goals=record["non_goals"],
            checks=tuple(SpecCheck(**item) for item in record["checks"]),
            files={
                path: FrozenFile(base64.b64decode(item["content"]), item["executable"])
                for path, item in record["files"].items()
            },
        )


@dataclass
class SpecOutcome:
    """How a change did against a frozen spec."""

    title: str = ""
    digest: str = ""
    """The approved digest the checks were frozen with."""
    checks: list[dict[str, Any]] = field(default_factory=list)
    """``id``, ``requirement``, ``command`` and ``exit_code`` of each check that ran."""
    by_hand: list[dict[str, str]] = field(default_factory=list)
    """``id``, ``requirement`` and ``by_hand`` of each check a person still has to do."""
    edited: list[str] = field(default_factory=list)
    """Frozen files the change edited or deleted. The check ignored those edits."""
    pending: list[str] = field(default_factory=list)
    """Checks that fail but also failed before the change, so other work must meet them.

    Only a Super-Agent ticket has these: it does one part of the spec."""

    @classmethod
    def from_record(cls, record: Any) -> SpecOutcome | None:
        """Read a saved record; ``None`` when the run had no spec, as in older reports."""
        if isinstance(record, cls):
            return record
        if not isinstance(record, dict):
            return None
        return cls(
            title=str(record.get("title") or ""),
            digest=str(record.get("digest") or ""),
            checks=[dict(item) for item in record.get("checks") or []],
            by_hand=[dict(item) for item in record.get("by_hand") or []],
            edited=[str(item) for item in record.get("edited") or []],
            pending=[str(item) for item in record.get("pending") or []],
        )

    def summary(self) -> list[tuple[str, str]]:
        """Label and text of each line a person should read."""
        passed = sum(1 for check in self.checks if check["exit_code"] == 0)
        failing = [str(check["id"]) for check in self.checks if check["exit_code"] != 0]
        verdict = f"{passed} of {len(self.checks)} checks passed" if self.checks else "no check ran"
        if failing:
            verdict += f"; failed: {', '.join(failing)}"
        if self.pending:
            verdict += f"; left to other work: {', '.join(self.pending)}"
        lines = [("Spec", f"{self.title} ({self.digest[:12]}): {verdict}")]
        if self.edited:
            lines.append(("Frozen files edited (ignored)", ", ".join(self.edited)))
        for item in self.by_hand:
            lines.append(("Check by hand", f"{item['id']}: {item['requirement']}"))
        return lines


def load_frozen_spec(
    path: str | Path, repository: str | Path, *, expected_digest: str | None = None
) -> FrozenSpec:
    """Read the approved spec at *path* and its check files from *repository*.

    Args:
        path: The spec's Markdown file, inside the repository or not.
        repository: Folder its check files are relative to.
        expected_digest: The approved digest, kept somewhere an agent cannot
            write. Without it, the digest recorded in the file is trusted.

    Raises:
        SpecError: The spec is not approved, cannot be used, or differs from
            what was approved. For a difference, the message has both digests.
    """
    source = Path(path).expanduser()
    root = Path(repository).expanduser().resolve()
    try:
        header, body = _split_header(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"Cannot read the spec {source}: {exc}"
        raise SpecError(msg) from exc
    if header.get("record") != "spec":
        msg = f"{source} is not a change spec: its header has no `record: spec`."
        raise SpecError(msg)
    if header.get("status") != "decided":
        found = header.get("status") or "none"
        msg = f"The spec {source} is not approved: its status is {found}, not decided."
        raise SpecError(msg)
    sections = _split_sections(body)
    digest = spec_digest(sections)
    _require_digest("frozen_sha256 in the spec", header.get("frozen_sha256", ""), digest)
    if expected_digest is not None:
        _require_digest("the digest you gave", expected_digest.strip().lower(), digest)
    checks = _read_checks(sections)
    return FrozenSpec(
        title=header.get("title") or source.stem,
        digest=digest,
        goal=sections.get("Goal", "").strip(),
        non_goals=sections.get("Non-goals", "").strip(),
        checks=checks,
        files=_read_files(sections, root),
    )


def spec_digest(sections: Mapping[str, str]) -> str:
    """Return the SHA-256 of a spec's frozen sections, as agent-toolkit computes it."""
    text = "".join(f"## {name}\n{sections.get(name, '').strip()}\n" for name in FROZEN_SECTIONS)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def describe_spec(spec: FrozenSpec | None) -> str:
    """Task text that gives the model the approved spec; empty without one."""
    if spec is None:
        return ""
    checks = "\n".join(
        f"- {check.id}: {check.requirement} "
        + (f"(checked by `{check.command}`)" if check.command else "(a person checks this)")
        for check in spec.checks
    )
    text = (
        f"\n\nA person approved this spec for the change: {spec.title}\n\n"
        f"Goal:\n{spec.goal}\n\nNon-goals, which the change must not do:\n{spec.non_goals}\n\n"
        f"Acceptance checks:\n{checks}"
    )
    if spec.files:
        listed = "\n".join(f"- {path}" for path in spec.files)
        text += (
            "\n\nThese files are frozen. The checks run with the approved versions, so "
            f"editing them has no effect:\n{listed}\nIf one is wrong, say so in your answer."
        )
    return text


def edited_files(spec: FrozenSpec, workspace: Path) -> list[str]:
    """Return the frozen files that differ from their approved bytes in *workspace*."""
    return sorted(
        path for path, item in spec.files.items() if _content(workspace / path) != item.content
    )


def target_in(checkout: Path, rel_path: str, *, parent: bool = False) -> Path:
    """Resolve *rel_path*, or the folder it is in, refusing a place outside *checkout*."""
    root = checkout.resolve()
    if Path(rel_path).is_absolute():
        msg = f"Verifier file path must be relative: {rel_path}"
        raise ValueError(msg)
    target = root / rel_path
    target = (target.parent if parent else target).resolve()
    if not target.is_relative_to(root) or (target == root and not parent):
        msg = f"Verifier file path escapes verifier checkout: {rel_path}"
        raise ValueError(msg)
    return target


def write_frozen_files(spec: FrozenSpec | None, checkout: Path) -> None:
    """Put the approved check files in *checkout*, whatever a change left there."""
    if spec is None:
        return
    for rel_path, item in spec.files.items():
        # The folder, not the file, is resolved: a link in the file's place goes.
        folder = target_in(checkout, rel_path, parent=True)
        target = folder / Path(rel_path).name
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink(missing_ok=True)
        folder.mkdir(parents=True, exist_ok=True)
        target.write_bytes(item.content)
        if item.executable:
            target.chmod(target.stat().st_mode | 0o111)


@dataclass(frozen=True)
class CheckRun:
    """One acceptance check that ran."""

    check: SpecCheck
    exit_code: int
    output: str
    """What a person and the agent's next attempt read about it."""

    def record(self) -> dict[str, Any]:
        """Return the entry a :class:`SpecOutcome` keeps."""
        return {
            "id": self.check.id,
            "requirement": self.check.requirement,
            "command": self.check.command,
            "exit_code": self.exit_code,
        }


async def run_spec_checks(
    checks: Iterable[SpecCheck],
    prepared: Path,
    run: Callable[[Path, str], Awaitable[ExecResult]],
) -> list[CheckRun]:
    """Run *checks* on *prepared*, a checkout that already has the approved files.

    Each check gets its own copy of the checkout, so code that one check runs
    cannot change what the next one reads.
    """
    runs: list[CheckRun] = []
    for check in checks:
        with tempfile.TemporaryDirectory(dir=prepared.parent) as folder:
            checkout = Path(folder) / "checkout"
            shutil.copytree(prepared, checkout, symlinks=True)
            done = await run(checkout, check.command)
        text = _command_output(check, done.exit_code, done.stdout + done.stderr)
        runs.append(CheckRun(check, done.exit_code, text))
    return runs


def new_outcome(spec: FrozenSpec, *, edited: list[str]) -> SpecOutcome:
    """Return the outcome of a change against *spec* before any check has run."""
    return SpecOutcome(
        title=spec.title,
        digest=spec.digest,
        by_hand=[
            {"id": item.id, "requirement": item.requirement, "by_hand": item.by_hand}
            for item in spec.checks
            if not item.command
        ],
        edited=edited,
    )


def _command_output(check: SpecCheck, exit_code: int, output: str) -> str:
    """One check's result for the report and for the agent's next attempt."""
    return (
        f"== {check.id}: {check.requirement}\n$ {check.command}\n"
        f"{output[-_KEPT_OUTPUT_CHARS:].rstrip()}\n(exit {exit_code})\n"
    )


def describe_outcome(result: VerificationResult) -> str:
    """Say for a person how a spec's checks went, with the output of the ones that failed."""
    if result.reason == "verified":
        head = "Every check passed."
    elif result.reason == "check_failed":
        head = "The work does not meet the spec yet."
    else:
        head = f"The checks could not run ({result.reason})."
    lines = [head]
    if result.spec is not None:
        lines += [f"{label}: {text}" for label, text in result.spec.summary()]
    lines += result.notes
    if result.stderr.strip():
        lines += ["", result.stderr.rstrip()]
    return "\n".join(lines)


def _content(path: Path) -> bytes | None:
    # A link could point at the approved bytes now and at others later.
    if path.is_symlink() or not path.is_file():
        return None
    return path.read_bytes()


def _require_digest(source: str, approved: str, found: str) -> None:
    if not approved:
        msg = f"The spec is not frozen: there is no {source}. Its digest is {found}."
        raise SpecError(msg)
    if approved != found:
        msg = (
            "The spec changed after it was approved.\n"
            f"Approved ({source}): {approved}\nFound: {found}"
        )
        raise SpecError(msg)


def _split_header(text: str) -> tuple[dict[str, str], str]:
    lines = text.split("\n")
    if lines[0].strip() != "---" or "---" not in lines[1:]:
        return {}, text
    end = lines.index("---", 1)
    fields = {
        match.group(1): match.group(2).strip().strip("'\"")
        for match in map(_HEADER_LINE.match, lines[1:end])
        if match
    }
    return fields, "\n".join(lines[end + 1 :])


def _split_sections(body: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current: str | None = None
    in_fence = False
    for line in body.split("\n"):
        if _FENCE.match(line.strip()):
            in_fence = not in_fence
        match = None if in_fence else _HEADING.match(line)
        if match:
            current = match.group(1)
            sections[current] = ""
        elif current is not None:
            sections[current] += line + "\n"
    return sections


def _table(section: str, text: str, columns: tuple[str, ...]) -> list[dict[str, str]]:
    """Return the rows of the first table that has *columns*."""
    rows = [
        [cell.strip() for cell in line.strip().removeprefix("|").removesuffix("|").split("|")]
        for line in text.split("\n")
        if line.strip().startswith("|")
    ]
    for index, head in enumerate(rows):
        if not set(columns) <= set(head):
            continue
        found = []
        for row in rows[index + 1 :]:
            if all(re.fullmatch(r":?-+:?", cell) for cell in row):
                continue
            if len(row) != len(head):
                msg = (
                    f"`{section}` has a row with {len(row)} cells instead of {len(head)}. "
                    "A command with a | belongs in a script."
                )
                raise SpecError(msg)
            found.append(dict(zip(head, row, strict=True)))
        return found
    msg = f"`{section}` needs a table with the columns {', '.join(columns)}."
    raise SpecError(msg)


def _read_checks(sections: Mapping[str, str]) -> tuple[SpecCheck, ...]:
    name = "Acceptance checks"
    checks: list[SpecCheck] = []
    for row in _table(name, sections.get(name, ""), ("#", "What must be true", "Command")):
        command = row["Command"]
        by_hand = command.strip("`\"'").strip()
        if len(command) > 1 and command[0] == command[-1] == "`":
            command = command.strip("`").strip()
        if not command:
            msg = f"Check {row['#']} has no command. Write `By hand: who looks at what` instead."
            raise SpecError(msg)
        manual = by_hand.lower().startswith("by hand")
        checks.append(
            SpecCheck(
                id=row["#"],
                requirement=row["What must be true"],
                command="" if manual else command,
                by_hand=by_hand if manual else "",
            )
        )
    if not any(check.command for check in checks):
        msg = "The spec has no check that a command decides, so a run cannot be verified by it."
        raise SpecError(msg)
    return tuple(checks)


def _read_files(sections: Mapping[str, str], root: Path) -> dict[str, FrozenFile]:
    name = "Check files"
    text = sections.get(name, "")
    if text.strip().lower().startswith("none:"):
        return {}
    files: dict[str, FrozenFile] = {}
    total = 0
    for row in _table(name, text, ("File", "SHA-256")):
        path, approved = row["File"].strip("`"), row["SHA-256"].strip("`")
        _require_repository_path(path)
        if not _SHA256.fullmatch(approved):
            msg = f"The check file {path} has no SHA-256 digest in the spec."
            raise SpecError(msg)
        target = root / path
        if not target.resolve().is_relative_to(root) or not target.is_file():
            msg = f"The check file {path} does not exist in {root}."
            raise SpecError(msg)
        total += target.stat().st_size
        if total > MAX_FROZEN_BYTES:
            msg = f"The spec's check files total more than {MAX_FROZEN_BYTES} bytes."
            raise SpecError(msg)
        content = target.read_bytes()
        found = hashlib.sha256(content).hexdigest()
        if found != approved:
            msg = (
                f"The check file {path} changed after the spec was approved.\n"
                f"Approved: {approved}\nFound: {found}"
            )
            raise SpecError(msg)
        files[path] = FrozenFile(content, executable=bool(target.stat().st_mode & 0o100))
    if not files:
        msg = "`Check files` lists no file. Write `None:` and the reason if there is none."
        raise SpecError(msg)
    return files


def _require_repository_path(path: str) -> None:
    parts = path.split("/")
    if (
        "\\" in path
        or re.match(r"[A-Za-z]:", path)
        or any(part in ("", ".", "..") for part in parts)
        or parts[0].lower() == ".git"
    ):
        msg = f"The check file {path!r} is not a path inside the repository."
        raise SpecError(msg)
