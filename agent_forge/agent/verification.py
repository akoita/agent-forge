"""Verify a run's result from an independently prepared checkout.

Two result kinds share one verifier. A *patch* run is checked by applying its
diff to a clean checkout of the base revision. An *artifacts* run declares
output paths instead: only those files are copied into the clean checkout, so
the check sees the original inputs plus the outputs and nothing else the agent
changed (#291).

A run may also name *protected paths*: globs for the check's own files, such as
tests. A result that changes one returns ``check_tampered`` unless the run
allows it, and the report lists the protected files it changed either way
(#827).
"""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.host_git import isolated_git_env, safe_git_argv
from agent_forge.llm.errors import SandboxError
from agent_forge.sandbox.factory import create_sandbox

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

    from agent_forge.sandbox.base import Sandbox, SandboxConfig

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
    protected_changes: list[str] = field(default_factory=list)
    """Protected files the result changed, relative to the workspace root."""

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


def normalize_protected_paths(patterns: list[str] | tuple[str, ...] | None) -> list[str]:
    """Validate protected path globs, relative to the workspace root.

    A pattern ending in ``/`` protects everything under that folder.

    Raises:
        ValueError: A pattern is absolute, empty, or climbs out of the workspace.
    """
    out: list[str] = []
    for raw in patterns or ():
        pattern = raw.strip().replace("\\", "/").removeprefix("./")
        if not pattern or pattern.startswith("/") or ".." in Path(pattern).parts:
            msg = f"Protected path must be relative to the workspace: {raw!r}"
            raise ValueError(msg)
        if pattern not in out:
            out.append(pattern)
    return out


def match_protected(paths: list[str] | tuple[str, ...], patterns: list[str]) -> list[str]:
    """Return the sorted *paths* that match a protected pattern.

    ``*`` also matches ``/``, so ``tests/*`` covers nested files. A pattern
    ending in ``/`` matches everything under that folder.
    """
    hits: set[str] = set()
    for path in paths:
        for pattern in patterns:
            if pattern.endswith("/"):
                if path.startswith(pattern):
                    hits.add(path)
                    break
            elif path == pattern or fnmatch.fnmatchcase(path, pattern):
                hits.add(path)
                break
    return sorted(hits)


def protection_settings(
    config: object,
    *,
    protected_paths: list[str] | tuple[str, ...] | None = None,
    allow_protected_edits: bool | None = None,
) -> dict[str, Any]:
    """Return ``VerificationWorkspace`` keyword arguments for check protection.

    Reads ``[verify]`` from *config* (a ``ForgeConfig``) and adds the caller's
    *protected_paths*. *allow_protected_edits*, when given, replaces the
    configured value.
    """
    from agent_forge.config import VerifySettings

    settings = getattr(config, "verify", None)
    if not isinstance(settings, VerifySettings):
        settings = VerifySettings()
    paths = normalize_protected_paths([*settings.protected_paths, *(protected_paths or ())])
    allow = (
        settings.allow_protected_edits if allow_protected_edits is None else allow_protected_edits
    )
    return {"protected_paths": paths, "allow_protected_edits": bool(allow)}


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
) -> bytes:
    env = isolated_git_env(extra_env)
    result = subprocess.run(  # noqa: S603
        safe_git_argv(directory, "-c", "core.hooksPath=" + os.devnull, *args),
        cwd=directory,
        input=patch,
        env=env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        msg = f"Git {args[0]} failed: {detail}"
        raise ValueError(msg)
    return result.stdout


def _has_committed_head(directory: Path) -> bool:
    try:
        _git(directory, "rev-parse", "--verify", "HEAD")
    except ValueError:
        return False
    return True


def _copy_greenfield_seed_files(source: Path, destination: Path) -> None:
    for entry in source.iterdir():
        if entry.name == ".git":
            continue
        target = destination / entry.name
        if entry.is_dir() and not entry.is_symlink():
            shutil.copytree(entry, target, symlinks=True)
        else:
            shutil.copy2(entry, target, follow_symlinks=False)


class VerificationWorkspace:
    """Pair an editable checkout with an independent verifier checkout."""

    def __init__(
        self,
        repository: str,
        command: str,
        *,
        base_revision: str | None = None,
        initial_patch: str = "",
        extra_verifier_files: dict[str, str] | None = None,
        outputs: list[str] | None = None,
        protected_paths: list[str] | None = None,
        allow_protected_edits: bool = False,
    ) -> None:
        """Select the repository and caller-supplied verification command.

        Pass *outputs* (paths or globs relative to the workspace) for a task
        whose result is a set of files rather than a patch. Pass
        *protected_paths* to fail a result that changes the check's own files
        with ``check_tampered``; *allow_protected_edits* keeps such a result
        verifiable and only lists the files.
        """
        self._repository = Path(repository).resolve()
        self._command = command
        self._outputs = normalize_output_patterns(outputs)
        self._protected = normalize_protected_paths(protected_paths)
        self._allow_protected_edits = allow_protected_edits
        self._requested_base_revision = base_revision
        self._initial_patch = initial_patch
        self._extra_verifier_files = dict(extra_verifier_files or {})
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self.workspace: Path
        self.base_revision: str
        self._verifier: Path

    @property
    def command(self) -> str:
        """Return the verification command run in the clean checkout."""
        return self._command

    @property
    def outputs(self) -> list[str]:
        """Return the declared output paths; empty for a patch task."""
        return list(self._outputs)

    @property
    def protected_paths(self) -> list[str]:
        """Return the protected path globs; empty when none are set."""
        return list(self._protected)

    def _bootstrap_greenfield_repo(self, root: Path) -> tuple[Path, str]:
        bootstrap = root / "bootstrap"
        bootstrap.mkdir()
        _copy_greenfield_seed_files(self._repository, bootstrap)
        _git(bootstrap, "init", "-q")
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
            for destination in (self.workspace, self._verifier):
                _git(
                    root,
                    "clone",
                    "--no-local",
                    "--no-checkout",
                    "--template=",
                    "--",
                    str(source_repo),
                    str(destination),
                )
                _git(destination, "checkout", "--detach", self.base_revision)
            if self._initial_patch:
                _git(
                    self.workspace,
                    "apply",
                    "-",
                    patch=self._initial_patch.encode(errors="surrogateescape"),
                )
        except BaseException:
            temporary.cleanup()
            raise
        self._temporary = temporary
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        """Remove the temporary checkouts."""
        if self._temporary is not None:
            self._temporary.cleanup()

    def _capture_patch(self) -> bytes:
        return self._capture()[0]

    def _capture(self) -> tuple[bytes, list[str]]:
        """Return the candidate diff and every path it adds, changes or deletes."""
        git_dir = str(self._verifier / ".git")
        # Untracked caches that running tests leave behind are never part of
        # the change. info/exclude only affects untracked files, so a repo
        # that tracks such paths keeps its edits to them.
        exclude = self._verifier / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("\n".join(_UNTRACKED_CACHE_PATTERNS) + "\n", encoding="utf-8")
        _git(
            self._verifier,
            "--git-dir",
            git_dir,
            "--work-tree",
            str(self.workspace),
            "add",
            "--all",
            "--",
            ".",
        )
        try:
            patch = _git(
                self._verifier,
                "diff",
                "--cached",
                "--binary",
                "--no-ext-diff",
                "--no-textconv",
                self.base_revision,
                "--",
            )
            # --no-renames lists both sides of a move, so moving a test away counts.
            names = _git(
                self._verifier,
                "diff",
                "--cached",
                "--name-only",
                "--no-renames",
                "-z",
                self.base_revision,
                "--",
            )
            changed = [name for name in names.decode(errors="surrogateescape").split("\0") if name]
            return patch, changed
        finally:
            _git(self._verifier, "read-tree", self.base_revision)

    def capture_patch(self) -> str:
        """Capture the candidate workspace diff against the pinned base revision."""
        return self._capture_patch().decode(errors="surrogateescape")

    def _write_extra_verifier_files(self) -> None:
        verifier_root = self._verifier.resolve()
        for rel_path, content in self._extra_verifier_files.items():
            if Path(rel_path).is_absolute():
                msg = f"Verifier file path must be relative: {rel_path}"
                raise ValueError(msg)
            target = (verifier_root / rel_path).resolve()
            if not target.is_relative_to(verifier_root) or target == verifier_root:
                msg = f"Verifier file path escapes verifier checkout: {rel_path}"
                raise ValueError(msg)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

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
        for rel, data in found.items():
            target = (verifier_root / rel).resolve()
            if not target.is_relative_to(verifier_root):  # pragma: no cover - guarded above
                msg = f"Output path escapes verifier checkout: {rel}"
                raise ValueError(msg)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        result.artifacts = {rel: base64.b64encode(data).decode() for rel, data in found.items()}
        return None

    async def verify(
        self,
        config: SandboxConfig,
        candidate: Sandbox,
        *,
        sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
    ) -> VerificationResult:
        """Apply the candidate patch in the verifier checkout and run the check."""
        result = VerificationResult(
            self.base_revision,
            "",
            "verification_error",
            self._command,
            kind="artifacts" if self._outputs else "patch",
        )
        try:
            await candidate.stop()
            if self._outputs:
                staged = self._stage_outputs(result)
                if staged is not None:
                    return staged
                result.protected_changes = match_protected(list(result.artifacts), self._protected)
            else:
                # Git operations are bounded. Complete each one before removing the workspaces.
                patch, changed = self._capture()
                if not patch:
                    return replace(result, reason="empty_patch")
                result.patch = patch.decode(errors="surrogateescape")
                result.protected_changes = match_protected(changed, self._protected)
            if result.protected_changes and not self._allow_protected_edits:
                return replace(
                    result,
                    reason="check_tampered",
                    stderr="The result changes protected check files: "
                    + ", ".join(result.protected_changes),
                )
            if not self._outputs:
                _git(self._verifier, "apply", "-", patch=result.patch_bytes)
            self._write_extra_verifier_files()
            verification_config = replace(
                config,
                network_enabled=False,
                writable_cache_mounts=False,
                published_ports=[],
                allowed_egress_domains=[],
                setup_command="",
            )
            sandbox = (sandbox_factory or create_sandbox)(verification_config)
            try:
                await sandbox.start(str(self._verifier), verification_config)
                check = await sandbox.exec(
                    self._command, timeout_seconds=config.check_timeout_cap_seconds
                )
            finally:
                await sandbox.stop()
            return replace(
                result,
                reason="verified" if check.exit_code == 0 else "check_failed",
                exit_code=check.exit_code,
                stdout=check.stdout,
                stderr=check.stderr,
            )
        except (
            ValueError,
            OSError,
            RuntimeError,
            SandboxError,
            subprocess.TimeoutExpired,
        ) as exc:
            return replace(result, stderr=str(exc))
