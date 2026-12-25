"""Review a release against the plan its owner froze before it (#862).

A *Release record* says, before a release, which signals will show that it did
its job, when to read them, and which results mean keep, adjust or roll back.
Its owner freezes that plan by a digest. After the release this module reads
the signals that a command decides, on the published artifact, fills in the
results and proposes one of the three decisions. The owner decides.

The record's format is defined by agent-toolkit's ``product-file`` skill
(``references/release-record.md``). One column is read beyond it: an optional
``Command`` in *Evidence needed*, as change specs have in *Acceptance checks*.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig

FROZEN_SECTIONS = ("Goal", "Evidence needed", "When to check", "Triggers")
"""Sections the owner's digest covers, in digest order."""

Verdict = Literal["Meets", "Misses", "Not enough evidence", "Pending"]
Decision = Literal["keep", "adjust", "roll back", "wait"]

VERSION_PLACEHOLDER = "{version}"
"""Stands for the release's version in a signal's command."""

_HEADER_LINE = re.compile(r"^([A-Za-z0-9_-]+):\s*(.*)$")
_HEADING = re.compile(r"^##\s+(.+?)\s*$")
_FENCE = re.compile(r"^(```|~~~)")
_VERSION = re.compile(r"\bv?(\d+\.\d+(?:\.\d+)?(?:[-+.\w]*\w)?)")
_SIGNAL_ID = re.compile(r"\b[A-Z]{1,3}\d+\b")
_CODE_SPAN = re.compile(r"`([^`]+)`")
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_TRIGGER = re.compile(r"^\s*[-*]\s*\*\*(Roll back|Adjust|Keep) if:?\*\*:?\s*(.*)$", re.IGNORECASE)
_KEPT_OUTPUT_CHARS = 300
_VERDICTS: dict[str, Verdict] = {
    "meets": "Meets",
    "misses": "Misses",
    "not enough evidence": "Not enough evidence",
    "pending": "Pending",
}


class ReleaseRecordError(ValueError):
    """The record cannot be reviewed; the message says why."""


@dataclass(frozen=True)
class Signal:
    """One row of *Evidence needed*."""

    id: str
    what: str
    source: str
    expected: str
    command: str = ""
    """Command that reads it, with the version filled in; empty when read by hand."""
    due: date | None = None
    """The first day a check reads it; ``None`` when no check gives a date."""


@dataclass(frozen=True)
class SignalResult:
    """One row of *Results*."""

    id: str
    confirmed: str
    """Whether the value was read on the released version, and how."""
    actual: str
    verdict: Verdict
    seconds: float | None = None
    by_hand: bool = False
    """Taken from the record as a person wrote it, not read by a command."""


@dataclass(frozen=True)
class ReleaseRecord:
    """A Release record, as far as a review needs it."""

    path: Path
    title: str
    owner: str
    version: str
    released_on: str
    frozen: Literal["frozen", "not frozen", "changed"]
    signals: tuple[Signal, ...]
    triggers: dict[str, str]
    """The owner's condition for ``roll back``, ``adjust`` and ``keep``."""
    results: dict[str, SignalResult] = field(default_factory=dict)
    """The *Results* rows already in the record, by signal."""


@dataclass(frozen=True)
class Proposal:
    """What the results suggest. The owner decides."""

    decision: Decision
    reason: str


@dataclass(frozen=True)
class ReleaseReview:
    """A record's results and the proposal they lead to."""

    record: ReleaseRecord
    results: tuple[SignalResult, ...]
    proposal: Proposal

    def to_json(self) -> dict[str, Any]:
        """The form every interface shows."""
        return {
            "record": str(self.record.path),
            "title": self.record.title,
            "owner": self.record.owner,
            "version": self.record.version,
            "released_on": self.record.released_on,
            "frozen": self.record.frozen,
            "results": [asdict(item) for item in self.results],
            "proposal": asdict(self.proposal),
        }


def load_release_record(path: str | Path, *, version: str = "") -> ReleaseRecord:
    """Read the Release record at *path*.

    Args:
        path: The Markdown record.
        version: The released version; read from the record's title when empty.

    Raises:
        ReleaseRecordError: Not a Release record, or a table that cannot be read.
    """
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReleaseRecordError(f"Could not read {source}: {exc}") from exc
    header, body = _split_header(text)
    if header.get("record") != "release":
        raise ReleaseRecordError(
            f"{source} is not a Release record: its header needs `record: release`."
        )
    sections = _split_sections(body)
    title = header.get("title") or source.stem
    found = version or (match.group(1) if (match := _VERSION.search(title)) else "")
    due = _due_dates(sections.get("When to check", ""))
    signals = tuple(
        Signal(
            id=row["#"],
            what=row.get("Signal", ""),
            source=row.get("Where it comes from", ""),
            expected=row.get("Expected value or range", "").replace(VERSION_PLACEHOLDER, found),
            command=_command(row.get("Command", ""), found),
            due=due.get(row["#"]),
        )
        for row in _table(sections.get("Evidence needed", ""), "#")
        if row["#"]
    )
    if not signals:
        raise ReleaseRecordError(
            f"{source} names no signal: `Evidence needed` needs a table with a `#` column."
        )
    approved = header.get("frozen_sha256", "")
    frozen: Literal["frozen", "not frozen", "changed"] = "not frozen"
    if approved:
        frozen = "frozen" if approved == release_digest(sections) else "changed"
    return ReleaseRecord(
        path=source,
        title=title,
        owner=header.get("owner", ""),
        version=found,
        released_on=header.get("released_on", ""),
        frozen=frozen,
        signals=signals,
        triggers=_triggers(sections.get("Triggers", "")),
        results=_recorded_results(sections.get("Results", "")),
    )


def release_digest(sections: dict[str, str]) -> str:
    """Return the SHA-256 of a record's frozen sections, as agent-toolkit computes it."""
    text = "".join(f"## {name}\n{sections.get(name, '').strip()}\n" for name in FROZEN_SECTIONS)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def review_release(
    record: ReleaseRecord,
    run: Callable[[str], Awaitable[ExecResult]] | None = None,
    *,
    today: date | None = None,
    timeout_exit_code: int = 124,
) -> ReleaseReview:
    """Fill in the results of *record* and propose a decision.

    Args:
        record: The record to review.
        run: Runs a signal's command on the published artifact. Without it no
            command runs, and only the results already in the record count.
        today: The day of the review; signals whose check is later stay pending.
        timeout_exit_code: The exit code of a command stopped at its time limit.
    """
    day = today or date.today()  # a check date is a local calendar day
    results: list[SignalResult] = []
    for signal in record.signals:
        written = record.results.get(signal.id)
        by_hand = not signal.command or run is None
        if by_hand and written is not None and written.verdict != "Pending":
            results.append(replace(written, by_hand=True))  # a person already read it
        elif signal.due is not None and signal.due > day:
            results.append(
                SignalResult(signal.id, "", f"check due {signal.due}", "Pending", by_hand=by_hand)
            )
        elif not signal.command or run is None:
            results.append(_by_hand(signal, written))
        else:
            results.append(await _read(signal, record.version, run, timeout_exit_code))
    return ReleaseReview(record, tuple(results), propose(record, results))


def propose(record: ReleaseRecord, results: list[SignalResult]) -> Proposal:
    """Say which of the owner's triggers the results point to.

    A trigger names the signals it is about. A miss on a signal that the roll
    back trigger names proposes a roll back; any other miss proposes an
    adjustment. Keep needs every signal to meet its expected value, on a plan
    that was frozen and not edited since.
    """
    if record.frozen == "changed":
        return Proposal(
            "wait",
            "The plan was edited after it was frozen, so it is no longer a test. "
            "Restore the frozen sections first.",
        )
    by_verdict: dict[str, list[str]] = {}
    for item in results:
        by_verdict.setdefault(item.verdict, []).append(item.id)
    missed = by_verdict.get("Misses", [])
    named = set(_SIGNAL_ID.findall(record.triggers.get("roll back", "")))
    severe = [signal for signal in missed if signal in named]
    if severe:
        return Proposal(
            "roll back",
            f"{_ids(severe)} missed, and the roll back trigger names "
            f"{'it' if len(severe) == 1 else 'them'}: {record.triggers.get('roll back', '')}",
        )
    if missed:
        return Proposal(
            "adjust",
            f"{_ids(missed)} missed. {record.triggers.get('adjust', '')}".strip(),
        )
    open_ = by_verdict.get("Pending", []) + by_verdict.get("Not enough evidence", [])
    if open_:
        verb = "has" if len(open_) == 1 else "have"
        return Proposal(
            "wait", f"No signal missed, but {_ids(sorted(open_))} still {verb} no verdict."
        )
    if record.frozen != "frozen":
        return Proposal(
            "wait",
            "Every signal meets its expected value, but the plan was never frozen, "
            "so it could have been written after the facts.",
        )
    return Proposal(
        "keep", f"Every signal meets its expected value. {record.triggers.get('keep', '')}".strip()
    )


def render_results(results: tuple[SignalResult, ...] | list[SignalResult]) -> str:
    """The *Results* table, in the record's own format."""
    lines = [
        "| Signal | Deployed version confirmed | Actual value | Verdict | Time to gather |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in results:
        took = "" if item.seconds is None else _took(item.seconds)
        lines.append(
            f"| {item.id} | {_cell(item.confirmed)} | {_cell(item.actual)} "
            f"| {item.verdict} | {took} |"
        )
    return "\n".join(lines) + "\n"


def write_results(review: ReleaseReview) -> None:
    """Replace the *Results* section of the record with the review's table.

    The section is outside the frozen plan, so the owner's digest still matches.
    """
    path = review.record.path
    lines = path.read_text(encoding="utf-8").split("\n")
    start = end = None
    in_fence = False
    for index, line in enumerate(lines):
        if _FENCE.match(line.strip()):
            in_fence = not in_fence
        match = None if in_fence else _HEADING.match(line)
        if not match:
            continue
        if start is not None:
            end = index
            break
        if match.group(1) == "Results":
            start = index
    if start is None:
        raise ReleaseRecordError(f"{path} has no `## Results` section to fill in.")
    table = render_results(review.results).rstrip("\n").split("\n")
    lines[start + 1 : end if end is not None else len(lines)] = ["", *table, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def sandbox_runner(
    config: SandboxConfig,
    factory: Callable[[SandboxConfig], Sandbox] | None = None,
    *,
    hosts: Sequence[str] = (),
) -> Callable[[str], Awaitable[ExecResult]]:
    """Return a runner that reads a signal in a sandbox, in an empty folder.

    The folder is not the checkout: a signal must come from what users install.
    The sandbox reaches the package registries, read-only, through the egress
    proxy, and the *hosts* the caller names, such as the one that serves the
    release's files. Nothing else opens.
    """
    from agent_forge.sandbox.base import sanitize_sandbox_env
    from agent_forge.sandbox.factory import create_sandbox
    from agent_forge.sandbox.output_stream import exec_keeping_output

    isolated = replace(
        config,
        timeout_seconds=config.check_timeout_cap_seconds,
        network_enabled=False,
        network_mode="allowlist" if hosts else "registries",
        writable_cache_mounts=True,
        published_ports=[],
        allowed_egress_domains=list(hosts),
        setup_command="",
        env_vars=sanitize_sandbox_env(dict(config.env_vars)),
    )

    async def _run(command: str) -> ExecResult:
        with tempfile.TemporaryDirectory(prefix="af-release-review-") as folder:
            sandbox = (factory or create_sandbox)(isolated)
            await sandbox.start(folder, isolated)
            try:
                return await exec_keeping_output(
                    sandbox, command, timeout_seconds=isolated.timeout_seconds
                )
            finally:
                await sandbox.stop()

    return _run


async def _read(
    signal: Signal,
    version: str,
    run: Callable[[str], Awaitable[ExecResult]],
    timeout_exit_code: int,
) -> SignalResult:
    if not version or version not in signal.command:
        # A command that does not name the release may read any version.
        return SignalResult(
            signal.id,
            "no: the command does not name the released version",
            "",
            "Not enough evidence",
        )
    began = time.monotonic()
    try:
        done = await run(signal.command)
    except Exception as exc:  # noqa: BLE001 - a signal that cannot be read is no evidence
        return SignalResult(
            signal.id, "no: the command could not run", _short(str(exc)), "Not enough evidence"
        )
    seconds = round(time.monotonic() - began, 1)
    output = (done.stdout + done.stderr).strip()
    confirmed = f"yes: the command names {version}"
    if done.exit_code == timeout_exit_code:
        return SignalResult(
            signal.id, confirmed, "stopped at the time limit", "Not enough evidence", seconds
        )
    wanted = _CODE_SPAN.findall(signal.expected)
    missing = [text for text in wanted if text not in output]
    if done.exit_code != 0:
        actual = f"exit {done.exit_code}: {_short(output)}"
        return SignalResult(signal.id, confirmed, actual, "Misses", seconds)
    if missing:
        actual = f"no `{missing[0]}` in: {_short(output)}"
        return SignalResult(signal.id, confirmed, actual, "Misses", seconds)
    return SignalResult(signal.id, confirmed, _short(output) or "exit 0", "Meets", seconds)


def _by_hand(signal: Signal, written: SignalResult | None) -> SignalResult:
    if written is None or (written.verdict == "Pending" and not written.actual):
        return SignalResult(signal.id, "", "not gathered yet", "Pending", by_hand=True)
    return replace(written, by_hand=True)


def _command(cell: str, version: str) -> str:
    text = cell.strip()
    if len(text) > 1 and text[0] == text[-1] == "`":
        text = text.strip("`").strip()
    if not text or text.strip("`\"'").lower().startswith("by hand"):
        return ""
    return text.replace(VERSION_PLACEHOLDER, version) if version else text


def _due_dates(text: str) -> dict[str, date]:
    """The first dated check of each signal."""
    found: dict[str, date] = {}
    for row in _table(text, "Signals"):
        match = _ISO_DATE.search(row.get("When", ""))
        if not match:
            continue
        try:
            when = date(*(int(part) for part in match.groups()))
        except ValueError:
            continue
        for signal in _SIGNAL_ID.findall(row["Signals"]):
            if signal not in found or when < found[signal]:
                found[signal] = when
    return found


def _triggers(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in text.split("\n"):
        match = _TRIGGER.match(line)
        if match:
            found[match.group(1).lower()] = match.group(2).strip()
    return found


def _recorded_results(text: str) -> dict[str, SignalResult]:
    found: dict[str, SignalResult] = {}
    for row in _table(text, "Signal"):
        verdict = _VERDICTS.get(row.get("Verdict", "").strip().lower())
        if verdict is None or not row["Signal"]:
            continue
        found[row["Signal"]] = SignalResult(
            id=row["Signal"],
            confirmed=row.get("Deployed version confirmed", ""),
            actual=row.get("Actual value", ""),
            verdict=verdict,
        )
    return found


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


def _table(text: str, column: str) -> list[dict[str, str]]:
    """Return the rows of the first table that has *column*, or none."""
    rows = [
        [cell.strip() for cell in line.strip().removeprefix("|").removesuffix("|").split("|")]
        for line in text.split("\n")
        if line.strip().startswith("|")
    ]
    for index, head in enumerate(rows):
        if column not in head:
            continue
        found = []
        for row in rows[index + 1 :]:
            if all(re.fullmatch(r":?-+:?", cell) for cell in row):
                continue
            if len(row) != len(head):
                msg = (
                    f"A table row has {len(row)} cells instead of {len(head)}: {' | '.join(row)}. "
                    "A command with a | belongs in a script."
                )
                raise ReleaseRecordError(msg)
            found.append(dict(zip(head, row, strict=True)))
        return found
    return []


def _ids(signals: list[str]) -> str:
    return ", ".join(signals)


def _short(text: str) -> str:
    one_line = " ".join(text.split())
    if len(one_line) <= _KEPT_OUTPUT_CHARS:
        return one_line
    return "..." + one_line[-_KEPT_OUTPUT_CHARS:]


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _took(seconds: float) -> str:
    return f"{seconds:g} s" if seconds < 90 else f"{seconds / 60:.1f} min"


__all__ = [
    "FROZEN_SECTIONS",
    "VERSION_PLACEHOLDER",
    "Proposal",
    "ReleaseRecord",
    "ReleaseRecordError",
    "ReleaseReview",
    "Signal",
    "SignalResult",
    "load_release_record",
    "propose",
    "release_digest",
    "render_results",
    "review_release",
    "sandbox_runner",
    "write_results",
]
