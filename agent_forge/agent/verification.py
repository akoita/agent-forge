"""Capture a coding patch and verify it from an independently prepared checkout."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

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

    @property
    def passed(self) -> bool:
        """Return whether the independent check succeeded."""
        return self.reason == "verified"


def _git(
    directory: Path,
    *args: str,
    patch: bytes | None = None,
    extra_env: dict[str, str] | None = None,
) -> bytes:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    if extra_env:
        env.update(extra_env)
    result = subprocess.run(  # noqa: S603
        ["git", "-c", "core.hooksPath=" + os.devnull, *args],  # noqa: S607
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
    ) -> None:
        """Select the repository and caller-supplied verification command."""
        self._repository = Path(repository).resolve()
        self._command = command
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
            return _git(
                self._verifier,
                "diff",
                "--cached",
                "--binary",
                "--no-ext-diff",
                "--no-textconv",
                self.base_revision,
                "--",
            )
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

    async def verify(
        self,
        config: SandboxConfig,
        candidate: Sandbox,
        *,
        sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
    ) -> VerificationResult:
        """Apply the candidate patch in the verifier checkout and run the check."""
        result = VerificationResult(self.base_revision, "", "verification_error", self._command)
        try:
            await candidate.stop()
            # Git operations are bounded. Complete each operation before removing the workspaces.
            patch = self._capture_patch()
            if not patch:
                return replace(result, reason="empty_patch")
            result.patch = patch.decode(errors="surrogateescape")
            _git(self._verifier, "apply", "-", patch=patch)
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
                check = await sandbox.exec(self._command, timeout_seconds=config.timeout_seconds)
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
