"""Read probed facts by running a declared command before and after the patch.

A probe is a command that prints one JSON value. It runs twice, in two
temporary copies of the repository: the base revision, and the base revision
with the candidate patch applied. Each copy also holds the repository's
untracked files, such as installed dependencies. The command runs only in a
sandbox with the network off. The repository's own working tree is never
changed.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from plugins.software_factory.sources import SourcedFacts, SourceError, _Git

if TYPE_CHECKING:
    from plugins.software_factory.inputs import Fact, FactProbe

NOT_RUN = "the probe was not run; pass --run-probes to run it in the sandbox"
_MAX_OUTPUT_BYTES = 4096
DEFAULT_TIMEOUT_SECONDS = 120


@dataclass(frozen=True)
class ProbeOutput:
    """What a probe command returned in one copy of the repository."""

    exit_code: int
    stdout: str
    stderr: str = ""


class ProbeRunner(Protocol):
    """Runs one probe command in one copy of the repository."""

    def __call__(self, tree: Path, command: str) -> ProbeOutput:
        """Run ``command`` with ``tree`` as the working directory."""
        ...


@dataclass(frozen=True)
class ProbeRecord:
    """What a probed value is bound to, for the report."""

    fact_id: str
    command: str
    base_revision: str
    patch_sha256: str
    ran: bool

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-ready mapping without local paths."""
        return {
            "fact_id": self.fact_id,
            "command": self.command,
            "base_revision": self.base_revision,
            "patch_sha256": self.patch_sha256,
            "ran": self.ran,
        }


def sandbox_runner(timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS) -> ProbeRunner:
    """Return a runner that uses the Agent Forge sandbox with the network off.

    The sandbox backend follows the usual ``auto`` choice and never falls back
    to running the command unsandboxed. No environment variable is passed in.
    """
    from agent_forge.sandbox.base import SandboxConfig
    from agent_forge.sandbox.factory import create_sandbox

    async def _run(tree: Path, command: str) -> ProbeOutput:
        config = SandboxConfig(
            backend="auto",
            network_enabled=False,
            network_mode="off",
            timeout_seconds=timeout_seconds,
        )
        sandbox = create_sandbox(config, repo_path=str(tree))
        await sandbox.start(str(tree), config)
        try:
            result = await sandbox.exec(command, timeout_seconds=timeout_seconds)
        finally:
            await sandbox.stop()
        return ProbeOutput(result.exit_code, result.stdout, result.stderr)

    def run(tree: Path, command: str) -> ProbeOutput:
        # Sandbox logs go to stderr so stdout stays the report alone.
        with contextlib.redirect_stdout(sys.stderr):
            return asyncio.run(_run(tree, command))

    return run


def _checkout(git: _Git, revision: str, patch: bytes | None, dest: Path, scratch: Path) -> None:
    """Write the tracked files of one side into ``dest`` or raise SourceError."""
    env = {**os.environ, "GIT_INDEX_FILE": str(scratch / f"{dest.name}.index")}
    steps: list[tuple[tuple[str, ...], bytes | None]] = [(("read-tree", revision), None)]
    if patch is not None:
        steps.append((("apply", "--cached", "-"), patch))
    steps.append((("checkout-index", "--all", f"--prefix={dest}{os.sep}"), None))
    for args, stdin in steps:
        result = git.run(*args, stdin=stdin, env=env)
        if result.returncode != 0:
            reason = result.stderr.decode(errors="replace").strip()
            msg = f"git {args[0]} failed: {reason}"
            raise SourceError(msg)


def _copy_untracked(git: _Git, repo: Path, dest: Path) -> None:
    """Copy the repository's untracked files into ``dest`` where nothing exists yet."""
    listed = git.run("ls-files", "--others", "--directory", "-z")
    if listed.returncode != 0:
        msg = f"git ls-files failed: {listed.stderr.decode(errors='replace').strip()}"
        raise SourceError(msg)
    for raw in listed.stdout.split(b"\0"):
        relative = os.fsdecode(raw).rstrip("/")
        if not relative:
            continue
        source, target = repo / relative, dest / relative
        if target.exists() or target.is_symlink():
            continue
        if any(parent.is_symlink() for parent in target.parents if parent != dest):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir() and not source.is_symlink():
            shutil.copytree(source, target, symlinks=True)
        elif source.is_symlink() or source.is_file():
            shutil.copy2(source, target, follow_symlinks=False)


def _read(output: ProbeOutput, where: str) -> tuple[Fact, str | None]:
    """Return the probed value, or the reason it cannot be used."""
    if output.exit_code != 0:
        return None, f"the probe exited with code {output.exit_code} at {where}"
    text = output.stdout.strip()
    if len(text.encode("utf-8", errors="replace")) > _MAX_OUTPUT_BYTES:
        return None, f"the probe printed more than {_MAX_OUTPUT_BYTES} bytes at {where}"
    try:
        value = json.loads(text)
    except ValueError:
        return None, f"the probe did not print one JSON value at {where}"
    if value is not None and not isinstance(value, str | int | bool):
        return None, f"the probe printed a {type(value).__name__} at {where}"
    return value, None


def _run_side(
    runner: ProbeRunner, tree: Path, probe: FactProbe, where: str
) -> tuple[Fact, str | None]:
    try:
        output = runner(tree, probe.command)
    except Exception as exc:  # noqa: BLE001 - any sandbox failure leaves the decision open
        return None, f"the probe could not run at {where}: {type(exc).__name__}: {exc}"
    return _read(output, where)


def resolve_probes(
    sourced: SourcedFacts, repo: Path, runner: ProbeRunner | None
) -> tuple[SourcedFacts, tuple[ProbeRecord, ...]]:
    """Run every probe on both sides and merge the values into the inputs.

    Args:
        sourced: The result of ``resolve_sources``.
        repo: A Git repository that contains ``candidate.base_revision``.
        runner: Runs a command in a copy of the repository. ``None`` runs
            nothing and marks every probed fact unavailable.

    Returns:
        The merged facts, and one record per probe for the report.

    Raises:
        SourceError: The base revision cannot be checked out.
    """
    inputs = sourced.inputs
    probes = sorted(inputs.fact_probes, key=lambda probe: probe.id)
    if not probes:
        return sourced, ()
    candidate = inputs.candidate
    digest = hashlib.sha256(candidate.patch_bytes).hexdigest()
    records = tuple(
        ProbeRecord(p.id, p.command, candidate.base_revision, digest, runner is not None)
        for p in probes
    )
    unavailable = dict(sourced.unavailable)
    if runner is None:
        unavailable.update({probe.id: NOT_RUN for probe in probes})
        return replace(sourced, unavailable=unavailable), records

    git = _Git(repo)
    baseline, proposed = dict(inputs.baseline), dict(inputs.proposed)
    with tempfile.TemporaryDirectory(prefix="software-factory-probe-") as scratch_name:
        scratch = Path(scratch_name)
        base_tree, proposed_tree = scratch / "base", scratch / "proposed"
        _checkout(git, candidate.base_revision, None, base_tree, scratch)
        _copy_untracked(git, repo, base_tree)
        patch_problem: str | None = None
        try:
            _checkout(git, candidate.base_revision, candidate.patch_bytes, proposed_tree, scratch)
            _copy_untracked(git, repo, proposed_tree)
        except SourceError as exc:
            patch_problem = f"the candidate patch does not apply: {exc}"
        for probe in probes:
            old, old_problem = _run_side(runner, base_tree, probe, "the base revision")
            if patch_problem is None:
                new, new_problem = _run_side(runner, proposed_tree, probe, "the proposed revision")
            else:
                new, new_problem = None, patch_problem
            problems = [problem for problem in (old_problem, new_problem) if problem]
            if problems:
                unavailable[probe.id] = "; ".join(problems)
                continue
            baseline[probe.id], proposed[probe.id] = old, new
    merged = inputs.model_copy(update={"baseline": baseline, "proposed": proposed})
    return SourcedFacts(merged, unavailable, dict(sourced.notes)), records
