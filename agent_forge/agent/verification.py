"""Verify a run's result from an independently prepared checkout.

Two result kinds share one verifier. A *patch* run is checked by applying its
diff to a clean checkout of the base revision. An *artifacts* run declares
output paths instead: only those files are copied into the clean checkout, so
the check sees the original inputs plus the outputs and nothing else the agent
changed (#291).

Either way, a run that changes a protected path is not verified unless it was
allowed to (#827). A patch that passes but edits existing tests is checked again
with the original tests, and the result says whether they still pass (#828).
"""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge.agent.check_integrity import (
    CHECK_TAMPERED_REASON,
    CheckIntegrity,
    match_paths,
    normalize_protected_paths,
)
from agent_forge.agent.check_sandbox import after_comparison, sandbox_record
from agent_forge.agent.command_names import NamedLikeCommand, named_like_command_in
from agent_forge.agent.frozen_spec import (
    FrozenSpec,
    SpecOutcome,
    edited_files,
    new_outcome,
    run_spec_checks,
    target_in,
    write_frozen_files,
)
from agent_forge.agent.inner_repositories import (
    inner_repositories,
    left_out_note,
    stage_inner_files,
)
from agent_forge.agent.live_folder import LiveFolder
from agent_forge.agent.original_tests import (
    CHECK_ERRORS,
    OriginalTests,
    compare_original_tests,
    edited_tests,
)
from agent_forge.agent.removed_code import RemovedCode, removed_code_in
from agent_forge.host_git import isolated_git_env, safe_git_argv
from agent_forge.observability import get_logger
from agent_forge.sandbox.devcontainer import describe_skipped_setup
from agent_forge.sandbox.factory import create_sandbox

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable
    from types import TracebackType

    from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig

logger = get_logger("agent")

# Tool and test caches excluded from a captured patch when untracked.
_UNTRACKED_CACHE_PATTERNS = (
    "__pycache__/",
    "*.py[cod]",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    ".hypothesis/",
    ".coverage",
    ".tox/",
    ".nox/",
)

# Total bytes of declared outputs a run may return; larger results fail verification.
MAX_ARTIFACT_BYTES = 5 * 1024 * 1024


@dataclass
class VerificationResult:
    """Evidence produced by the configured check."""

    base_revision: str
    patch: str
    reason: str
    command: str
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    kind: str = "patch"
    artifacts: dict[str, str] = field(default_factory=dict)
    integrity: CheckIntegrity | None = None
    """What the change did to protected files; ``None`` when the run protects none."""
    original_tests: OriginalTests | None = None
    """Whether edited tests also pass as they were; ``None`` when no comparison was needed."""
    spec: SpecOutcome | None = None
    """How the change did against a frozen spec; ``None`` when the run had none."""
    named_like_command: NamedLikeCommand | None = None
    """What a passing change adds under a name the check command uses; ``None`` when nothing."""
    notes: list[str] = field(default_factory=list)
    """What to know when reading the result, such as folders the check left out."""
    sandbox: dict[str, str] | None = None
    """The sandbox that ran the check, without paths; ``None`` when not recorded."""

    def __post_init__(self) -> None:
        """Accept the saved form of the nested records, plain mappings."""
        self.integrity = CheckIntegrity.from_record(self.integrity)
        self.original_tests = OriginalTests.from_record(self.original_tests)
        self.spec = SpecOutcome.from_record(self.spec)
        self.named_like_command = NamedLikeCommand.from_record(self.named_like_command)

    @property
    def passed(self) -> bool:
        """Return whether the independent check succeeded."""
        return self.reason == "verified"

    @property
    def patch_bytes(self) -> bytes:
        """Return the patch exactly as it is written to ``change.patch``."""
        return self.patch.encode("utf-8", errors="surrogateescape")

    @property
    def patch_sha256(self) -> str | None:
        """Return the SHA-256 of the patch bytes for a patch run, else ``None``.

        A digest identifies the checked change. It is not a signature and
        does not prove who produced the report.
        """
        if self.kind != "patch":
            return None
        return hashlib.sha256(self.patch_bytes).hexdigest()

    def artifact_manifest(self) -> dict[str, dict[str, object]]:
        """Return each output's size and SHA-256, without its content."""
        manifest: dict[str, dict[str, object]] = {}
        for path, encoded in sorted(self.artifacts.items()):
            data = base64.b64decode(encoded)
            manifest[path] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        return manifest

    def artifact_bytes(self) -> dict[str, bytes]:
        """Return each output's content, keyed by its workspace-relative path."""
        return {path: base64.b64decode(data) for path, data in self.artifacts.items()}


def normalize_output_patterns(patterns: list[str] | tuple[str, ...] | None) -> list[str]:
    """Validate declared output paths or globs, relative to the workspace root.

    Raises:
        ValueError: A pattern is absolute, empty, or climbs out of the workspace.
    """
    out: list[str] = []
    for raw in patterns or ():
        pattern = raw.strip().replace("\\", "/").removeprefix("./")
        if not pattern or pattern.startswith("/") or ".." in Path(pattern).parts:
            msg = f"Output path must be relative to the workspace: {raw!r}"
            raise ValueError(msg)
        if Path(pattern).parts[0] == ".git":
            msg = f"Output path may not be inside .git: {raw!r}"
            raise ValueError(msg)
        out.append(pattern)
    return out


def describe_outputs(outputs: list[str] | None) -> str:
    """Task text telling the model which files are its result; empty without outputs."""
    if not outputs:
        return ""
    listed = "\n".join(f"- {path}" for path in outputs)
    return (
        "\n\nYour result is these output files, relative to the workspace root:\n"
        f"{listed}\nOnly these files are kept and checked; other changes are discarded."
    )


def _collect_outputs(root: Path, patterns: list[str]) -> tuple[dict[str, bytes], list[str]]:
    """Return matched regular files under *root* and the patterns that matched none."""
    found: dict[str, bytes] = {}
    missing: list[str] = []
    resolved_root = root.resolve()
    files = [
        p
        for p in sorted(root.rglob("*"))
        if ".git" not in p.relative_to(root).parts and p.is_file() and not p.is_symlink()
    ]
    for pattern in patterns:
        matched = False
        for path in files:
            rel = path.relative_to(root).as_posix()
            if rel == pattern or fnmatch.fnmatchcase(rel, pattern):
                if not path.resolve().is_relative_to(resolved_root):
                    continue
                found[rel] = path.read_bytes()
                matched = True
        if not matched:
            missing.append(pattern)
    return found, missing


def _git(
    directory: Path,
    *args: str,
    patch: bytes | None = None,
    extra_env: dict[str, str] | None = None,
    ok: tuple[int, ...] = (0,),
) -> bytes:
    env = isolated_git_env(extra_env)
    result = subprocess.run(  # noqa: S603
        safe_git_argv(directory, "-c", "core.hooksPath=" + os.devnull, *args, env=env),
        cwd=directory,
        input=patch,
        env=env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode not in ok:
        detail = result.stderr.decode(errors="replace").strip()
        msg = f"Git {args[0]} failed: {detail}"
        raise ValueError(msg)
    return result.stdout


def describe_failure(exc: Exception) -> str:
    """Say for a person why the work could not be read, without git's whole command line."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"Git did not finish in {exc.timeout:.0f} seconds."
    return str(exc)


def _has_committed_head(directory: Path) -> bool:
    try:
        _git(directory, "rev-parse", "--verify", "HEAD")
    except ValueError:
        return False
    return True


def _copy_greenfield_seed_files(source: Path, destination: Path) -> None:
    """Copy the folder's files, also those of repositories inside it, without git data."""
    for entry in source.iterdir():
        if entry.name == ".git":
            continue
        target = destination / entry.name
        if entry.is_dir() and not entry.is_symlink():
            shutil.copytree(entry, target, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        else:
            shutil.copy2(entry, target, follow_symlinks=False)


def _setup_notes(reason: str, config: SandboxConfig) -> list[str]:
    """What the sandbox may have lacked, for a check that failed."""
    note = describe_skipped_setup(config) if reason == "check_failed" else ""
    return [note] if note else []


class VerificationWorkspace:
    """Pair an editable checkout with an independent verifier checkout."""

    def __init__(
        self,
        repository: str,
        command: str | None,
        *,
        base_revision: str | None = None,
        initial_patch: str = "",
        extra_verifier_files: dict[str, str] | None = None,
        outputs: list[str] | None = None,
        protected_paths: list[str] | None = None,
        allow_check_changes: bool = False,
        compare_original_tests: bool = False,
        test_paths: list[str] | None = None,
        spec: FrozenSpec | None = None,
        in_place: bool = False,
    ) -> None:
        """Select the repository and caller-supplied verification command.

        With *spec*, its approved checks run as well, each on its own copy with
        the approved check files; *command* may then be ``None``. With
        *in_place*, *repository* itself is the candidate: it is only read, and
        having no change to check is not a failure.

        Pass *outputs* (paths or globs relative to the workspace) for a task
        whose result is a set of files rather than a patch. A change to one of
        *protected_paths* fails the run unless *allow_check_changes* is set.
        With *compare_original_tests*, a passing patch that edits existing tests
        is also checked with the originals; *test_paths* adds to the names that
        mark a test.
        """
        if spec is None and command is None:
            msg = "Verification needs a command or a spec"
            raise ValueError(msg)
        self._repository = Path(repository).resolve()
        self._own_command = command
        self._spec = spec
        self._in_place = in_place
        self._outputs = normalize_output_patterns(outputs)
        self._protected_paths = normalize_protected_paths(protected_paths)
        self._allow_check_changes = allow_check_changes
        self._compare_original_tests = compare_original_tests
        self._test_paths = normalize_protected_paths(test_paths)
        self._requested_base_revision = base_revision
        self._initial_patch = initial_patch
        self._extra_verifier_files = dict(extra_verifier_files or {})
        self._left_out: list[str] = []
        self._last_checkpoint = initial_patch
        self.not_captured = ""
        """Why the last :meth:`capture_patch` returned an earlier patch; empty when it did not."""
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self.workspace: Path
        self.base_revision: str
        self._verifier: Path
        self._source: Path

    @property
    def command(self) -> str:
        """Return everything the check runs, as one shell command."""
        commands = [check.command for check in self._spec.commands] if self._spec else []
        if self._own_command is not None:
            commands.append(self._own_command)
        return commands[0] if len(commands) == 1 else " && ".join(f"({c})" for c in commands)

    @property
    def own_command(self) -> str | None:
        """Return the caller's command alone, without the spec's checks."""
        return self._own_command

    @property
    def outputs(self) -> list[str]:
        """Return the declared output paths; empty for a patch task."""
        return list(self._outputs)

    def _bootstrap_greenfield_repo(self, root: Path) -> tuple[Path, str]:
        bootstrap = root / "bootstrap"
        bootstrap.mkdir()
        _git(bootstrap, "init", "-q")
        if self._in_place:
            LiveFolder(_git, bootstrap, self._repository, root / "empty-index").copy_new_files(
                bootstrap
            )
            # Ignored files were not copied, and an ignored ignore file is missing here.
            _git(bootstrap, "add", "--all", "--force")
        else:
            _copy_greenfield_seed_files(self._repository, bootstrap)
            _git(bootstrap, "add", "--all")
        _git(
            bootstrap,
            "-c",
            "user.name=Agent Forge",
            "-c",
            "user.email=agent-forge@local",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--allow-empty",
            "-qm",
            "Initial greenfield workspace",
            extra_env={
                "GIT_AUTHOR_DATE": "1970-01-01T00:00:00Z",
                "GIT_COMMITTER_DATE": "1970-01-01T00:00:00Z",
            },
        )
        rev = _git(bootstrap, "rev-parse", "--verify", "HEAD").decode().strip()
        return bootstrap, rev

    def __enter__(self) -> VerificationWorkspace:
        """Prepare both workspaces at the same committed revision."""
        if not self._repository.is_dir():
            msg = f"Repository path does not exist or is not a directory: {self._repository}"
            raise ValueError(msg)
        temporary = tempfile.TemporaryDirectory(prefix="agent-forge-verify-")
        root = Path(temporary.name)
        self.workspace = root / "candidate"
        self._verifier = root / "verifier"
        try:
            if _has_committed_head(self._repository):
                source_repo = self._repository
                self.base_revision = (
                    _git(
                        self._repository,
                        "rev-parse",
                        "--verify",
                        self._requested_base_revision or "HEAD",
                    )
                    .decode()
                    .strip()
                )
            else:
                source_repo, bootstrap_rev = self._bootstrap_greenfield_repo(root)
                if self._requested_base_revision and self._requested_base_revision != bootstrap_rev:
                    msg = (
                        f"Requested base revision '{self._requested_base_revision}' not found "
                        "in uninitialized greenfield workspace"
                    )
                    raise ValueError(msg)
                self.base_revision = bootstrap_rev
            self._source = source_repo
            self._checkout_base(self._verifier)
            if self._in_place:
                self.workspace = self._repository
            else:
                self._checkout_base(self.workspace)
            if self._initial_patch:
                _git(
                    self.workspace,
                    "apply",
                    "-",
                    patch=self._initial_patch.encode(errors="surrogateescape"),
                )
            if not self._in_place:
                # The agent may read the approved checks even when they are not committed.
                write_frozen_files(self._spec, self.workspace)
        except BaseException:
            temporary.cleanup()
            raise
        self._temporary = temporary
        return self

    def _checkout_base(self, destination: Path) -> None:
        """Clone the base revision into the new folder *destination*."""
        _git(
            destination.parent,
            "clone",
            "--no-local",
            "--no-checkout",
            "--template=",
            "--",
            str(self._source),
            str(destination),
        )
        _git(destination, "checkout", "--detach", self.base_revision)

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        """Remove the temporary checkouts."""
        if self._temporary is not None:
            self._temporary.cleanup()

    def _stage_change(self, *, live: bool) -> None:
        """Record the candidate's files in the verifier's index."""
        empty_index = self._verifier.parent / "empty-index"
        if live:
            folder = LiveFolder(_git, self._verifier, self.workspace, empty_index)
            inner = folder.stage(with_inner=not self._in_place)
            self._left_out = inner if self._in_place else []
            return
        inner = inner_repositories(_git, self._verifier, self.workspace)
        _git(
            self._verifier,
            "--git-dir",
            str(self._verifier / ".git"),
            "--work-tree",
            str(self.workspace),
            "add",
            "--all",
            "--",
            ".",
            *(f":(exclude,literal,top){folder}" for folder in inner),
        )
        if inner:
            stage_inner_files(_git, self._verifier, self.workspace, inner, empty_index)

    def _capture_change(self, *, live: bool = False) -> tuple[bytes, dict[str, str]]:
        """Return the candidate's patch and the git status letter of each path in it.

        The files of a repository made inside the candidate are part of the patch.
        In the person's own folder such a repository may be there on purpose, so it
        is left out and the result names it.

        Pass *live* while commands may still change the candidate. Git then reads a
        copy that they cannot reach, and repositories that are too large are left
        out: the agent may still delete them. Otherwise they are an error.
        """
        # Untracked caches that running tests leave behind are never part of
        # the change. info/exclude only affects untracked files, so a repo
        # that tracks such paths keeps its edits to them.
        exclude = self._verifier / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("\n".join(_UNTRACKED_CACHE_PATTERNS) + "\n", encoding="utf-8")
        # The approved files are the person's own, so they are never part of the change.
        frozen = [f":(exclude,literal,top){path}" for path in self._frozen_paths]
        self._unlock_index()
        try:
            self._stage_change(live=live)
            patch = _git(
                self._verifier,
                "diff",
                "--cached",
                "--binary",
                "--no-ext-diff",
                "--no-textconv",
                self.base_revision,
                "--",
                ".",
                *frozen,
            )
            # Without rename detection a moved file is listed at both paths.
            listed = _git(
                self._verifier,
                "diff",
                "--cached",
                "--name-status",
                "--no-renames",
                "-z",
                self.base_revision,
                "--",
                ".",
                *frozen,
            )
            fields = listed.decode(errors="surrogateescape").split("\0")
            return patch, dict(zip(fields[1::2], fields[0::2], strict=False))
        finally:
            self._unlock_index()
            _git(self._verifier, "read-tree", self.base_revision)

    def _unlock_index(self) -> None:
        """Remove the lock of a git command that was killed after its time limit.

        Nothing else uses the verifier checkout, so no running git holds it.
        """
        (self._verifier / ".git" / "index.lock").unlink(missing_ok=True)

    def capture_patch(self) -> str:
        """Capture the diff against the pinned base revision, while the work may go on.

        When it cannot be captured, the last one is returned: a run must not end
        because its progress could not be saved. :attr:`not_captured` then says why.
        """
        self.not_captured = ""
        try:
            patch = self._capture_change(live=True)[0]
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            self.not_captured = describe_failure(exc)
            logger.warning("checkpoint_not_updated", detail=self.not_captured)
        else:
            self._last_checkpoint = patch.decode(errors="surrogateescape")
        return self._last_checkpoint

    def _write_extra_verifier_files(self, checkout: Path) -> None:
        for rel_path, content in self._extra_verifier_files.items():
            target = target_in(checkout, rel_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8"))
        write_frozen_files(self._spec, checkout)

    @property
    def _frozen_paths(self) -> list[str]:
        return list(self._spec.files) if self._spec is not None else []

    def _record_integrity(self, result: VerificationResult, changed: Iterable[str]) -> None:
        """Note on *result* which protected files are among the *changed* paths."""
        if self._protected_paths:
            result.integrity = CheckIntegrity(
                protected_paths=list(self._protected_paths),
                touched=match_paths(changed, self._protected_paths),
                allowed=self._allow_check_changes,
            )

    def _stage_outputs(self, result: VerificationResult) -> VerificationResult | None:
        """Copy the declared outputs into the verifier checkout.

        Returns a failed result when an output is missing or too large, else
        ``None`` with ``result.artifacts`` filled in.
        """
        found, missing = _collect_outputs(self.workspace, self._outputs)
        if missing:
            return replace(
                result,
                reason="missing_artifacts",
                stderr="No file matches the declared output(s): " + ", ".join(missing),
            )
        total = sum(len(data) for data in found.values())
        if total > MAX_ARTIFACT_BYTES:
            return replace(
                result,
                reason="artifacts_too_large",
                stderr=f"Outputs total {total} bytes; the limit is {MAX_ARTIFACT_BYTES}.",
            )
        verifier_root = self._verifier.resolve()
        changed: list[str] = []
        for rel, data in found.items():
            target = (verifier_root / rel).resolve()
            if not target.is_relative_to(verifier_root):  # pragma: no cover - guarded above
                msg = f"Output path escapes verifier checkout: {rel}"
                raise ValueError(msg)
            if not target.is_file() or target.read_bytes() != data:
                changed.append(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        self._record_integrity(result, changed)
        result.artifacts = {rel: base64.b64encode(data).decode() for rel, data in found.items()}
        return None

    def _apply_change(self, result: VerificationResult) -> dict[str, str]:
        """Record the candidate's patch on *result* and apply it in the verifier checkout.

        Returns the git status letter of each path in the patch.
        """
        # Nothing stops the commands of a session that works in the person's own folder.
        patch, statuses = self._capture_change(live=self._in_place)
        result.patch = patch.decode(errors="surrogateescape")
        if self._left_out:
            result.notes.append(left_out_note(self._left_out))
        edited = edited_files(self._spec, self.workspace) if self._spec else []
        self._record_integrity(result, [*statuses, *edited])
        if patch:
            _git(self._verifier, "apply", "-", patch=patch)
        return statuses

    def _named_like_command(self, statuses: dict[str, str]) -> NamedLikeCommand | None:
        """List the added paths named like a word of the check commands."""
        commands = [check.command for check in self._spec.commands] if self._spec else []
        return named_like_command_in(
            self._verifier,
            [*commands, self._own_command or ""],
            statuses,
            lambda *args: _git(self._verifier, *args),
            self.base_revision,
        )

    def _removed_code(self, statuses: dict[str, str]) -> RemovedCode | None:
        """Read what the change removed, before any check can alter the checkout."""
        edited = edited_tests(statuses, [*self._test_paths, *self._protected_paths])
        if not self._compare_original_tests or not edited:
            return None
        base = self.base_revision
        return removed_code_in(
            self._verifier,
            statuses,
            edited,
            lambda path: _git(self._verifier, "show", f"{base}:{path}"),
        )

    async def _compare_with_original_tests(
        self,
        patch: bytes,
        files: list[str],
        removed: RemovedCode | None,
        run_check: Callable[[Path, int], Awaitable[ExecResult]],
        deadline: float,
    ) -> OriginalTests:
        """Check *patch* again with the original versions of the tests in *files*."""

        async def _run(restored: list[str], limit: int) -> ExecResult:
            # A new checkout each time: build output of the edited tests must not be reused.
            with tempfile.TemporaryDirectory(dir=self._verifier.parent) as folder:
                checkout = Path(folder) / "checkout"
                self._checkout_base(checkout)
                _git(checkout, "apply", "-", patch=patch)
                _git(
                    checkout,
                    "checkout",
                    self.base_revision,
                    "--pathspec-from-file=-",
                    "--pathspec-file-nul",
                    patch="\0".join(restored).encode(errors="surrogateescape"),
                    extra_env={"GIT_LITERAL_PATHSPECS": "1"},
                )
                self._write_extra_verifier_files(checkout)
                return await run_check(checkout, limit)

        return await compare_original_tests(files, _run, deadline=deadline, removed=removed)

    async def _run_checks(
        self, result: VerificationResult, run: Callable[[Path, str], Awaitable[ExecResult]]
    ) -> tuple[int, str, str]:
        """Run the spec's checks, then the caller's command.

        Returns the first failure's exit code, or 0, and the output.
        """
        failed, stdout, stderr = await self._run_spec(result, run)
        if self._own_command is None:
            return failed, stdout, stderr
        check = await run(self._verifier, self._own_command)
        return failed or check.exit_code, stdout + check.stdout, stderr + check.stderr

    async def _run_spec(
        self, result: VerificationResult, run: Callable[[Path, str], Awaitable[ExecResult]]
    ) -> tuple[int, str, str]:
        """Run each check of the spec; return the first failure's exit code and the output."""
        spec = self._spec
        if spec is None:
            return 0, "", ""
        result.spec = new_outcome(spec, edited=edited_files(spec, self.workspace))
        done = await run_spec_checks(spec.commands, self._verifier, run)
        result.spec.checks = [item.record() for item in done]
        failed = next((item.exit_code for item in done if item.exit_code != 0), 0)
        failures = "".join(item.output for item in done if item.exit_code != 0)
        return failed, "".join(item.output for item in done), failures

    async def verify(
        self,
        config: SandboxConfig,
        candidate: Sandbox | None,
        *,
        sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
    ) -> VerificationResult:
        """Apply the candidate patch in the verifier checkout and run the check.

        *candidate* is the agent's sandbox, stopped first; ``None`` when there is none.
        """
        result = VerificationResult(
            self.base_revision,
            "",
            "verification_error",
            self.command,
            kind="artifacts" if self._outputs else "patch",
        )
        try:
            if candidate is not None:
                await candidate.stop()
            statuses: dict[str, str] = {}
            if self._outputs:
                staged = self._stage_outputs(result)
                if staged is not None:
                    return staged
            else:
                # Git operations are bounded. Complete each one before removing the workspaces.
                statuses = self._apply_change(result)
                if not result.patch and not self._in_place:
                    # An agent that only edited frozen checks changed nothing: say which.
                    spec = self._spec and new_outcome(
                        self._spec, edited=edited_files(self._spec, self.workspace)
                    )
                    return replace(result, reason="empty_patch", spec=spec or None)
            self._write_extra_verifier_files(self._verifier)
            removed = self._removed_code(statuses)
            # Read before the check runs: the check could alter the files.
            alike = self._named_like_command(statuses)
            verification_config = replace(
                config,
                network_enabled=False,
                writable_cache_mounts=False,
                published_ports=[],
                allowed_egress_domains=[],
                setup_command="",
            )

            async def _run_command(checkout: Path, command: str, limit: int) -> ExecResult:
                sandbox = (sandbox_factory or create_sandbox)(verification_config)
                try:
                    await sandbox.start(str(checkout), verification_config)
                    result.sandbox = sandbox_record(sandbox, result.sandbox)
                    return await sandbox.exec(command, timeout_seconds=limit)
                finally:
                    await sandbox.stop()

            async def _run_check(checkout: Path, limit: int) -> ExecResult:
                return await _run_command(checkout, self.command, limit)

            limit = config.check_timeout_cap_seconds
            # One limit covers the check and the comparison with the original tests.
            # Each check of a spec may take that long too, so they extend it.
            deadline = time.monotonic() + limit * (len(self._spec.commands) if self._spec else 1)
            exit_code, stdout, stderr = await self._run_checks(
                result, lambda checkout, command: _run_command(checkout, command, limit)
            )
            reason = "verified" if exit_code == 0 else "check_failed"
            if result.integrity is not None and result.integrity.tampered:
                # Whatever a check says after the agent changed it proves nothing.
                reason = CHECK_TAMPERED_REASON
            result.notes += _setup_notes(reason, config)
            edited = edited_tests(statuses, [*self._test_paths, *self._protected_paths])
            if self._compare_original_tests and reason == "verified" and edited:
                ran = result.sandbox
                result.original_tests = await self._compare_with_original_tests(
                    result.patch_bytes, edited, removed, _run_check, deadline
                )
                result.sandbox = after_comparison(ran, result.sandbox)
            return replace(
                result,
                named_like_command=alike if reason == "verified" else None,
                reason=reason,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
            )
        except CHECK_ERRORS as exc:
            return replace(result, stderr=str(exc))


async def check_folder(
    repository: str,
    spec: FrozenSpec,
    config: SandboxConfig,
    *,
    sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
) -> VerificationResult:
    """Run *spec*'s checks on a clean copy of the folder as it is now.

    The copy holds the last commit plus every change since, without the files
    Git ignores. *repository* is only read.
    """
    with VerificationWorkspace(repository, None, spec=spec, in_place=True) as workspace:
        return await workspace.verify(config, None, sandbox_factory=sandbox_factory)
