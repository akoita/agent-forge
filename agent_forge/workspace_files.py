"""Reading files strictly inside one folder: no traversal, no symlink that leaves it."""

from __future__ import annotations

import os
import posixpath
from pathlib import Path
from typing import Any

from agent_forge.contained_files import read_file
from agent_forge.host_git import names_git_dir


class PayloadTooLargeError(ValueError):
    """Raised when a workspace file read/write exceeds the configured byte cap."""


class WorkspaceFiles:
    """Safe paths and text reads inside one folder."""

    def __init__(self, root_dir: str | Path, *, max_file_bytes: int = 1_048_576) -> None:
        resolved = Path(root_dir).resolve()
        if not resolved.is_dir():
            msg = f"Workspace root must be an existing directory: {root_dir!r}"
            raise ValueError(msg)
        self._root = resolved
        self._root_prefix = str(resolved) + os.sep
        self._max_file_bytes = max_file_bytes

    @property
    def root(self) -> Path:
        """Resolved canonical workspace root directory."""
        return self._root

    def _is_within_root(self, candidate: Path) -> bool:
        return candidate == self._root or str(candidate).startswith(self._root_prefix)

    def _validate_relative_parts(self, rel_path: str, *, allow_root: bool) -> list[str]:
        if "\x00" in rel_path or "\\" in rel_path:
            msg = f"Invalid path characters in {rel_path!r}"
            raise ValueError(msg)
        cleaned = rel_path.strip()
        if not cleaned or cleaned == ".":
            if allow_root:
                return []
            msg = "Workspace path must not be empty"
            raise ValueError(msg)
        if cleaned.startswith("/"):
            msg = f"Absolute workspace paths are forbidden: {rel_path!r}"
            raise ValueError(msg)
        normalized = posixpath.normpath(cleaned)
        parts = [p for p in normalized.split("/") if p and p != "."]
        if any(p == ".." for p in parts) or any(map(names_git_dir, parts)):
            msg = f"Path escapes allowed workspace boundary: {rel_path!r}"
            raise ValueError(msg)
        return parts

    def _check_ancestor_symlinks(self, parts: list[str]) -> None:
        current = self._root
        for part in parts:
            current = current / part
            if current.exists() or current.is_symlink():
                if not self._is_within_root(current.resolve()):
                    msg = f"Symlink escapes workspace root: {part!r}"
                    raise ValueError(msg)
            else:
                break

    def resolve_safe_path(self, rel_path: str, *, allow_root: bool = False) -> Path:
        """Resolve *rel_path* inside :attr:`root`, blocking traversal and symlink escapes."""
        parts = self._validate_relative_parts(rel_path, allow_root=allow_root)
        if not parts:
            return self._root
        self._check_ancestor_symlinks(parts)
        candidate = (self._root / Path(*parts)).resolve()
        if not self._is_within_root(candidate) or candidate == self._root:
            msg = f"Resolved path escapes workspace boundary: {rel_path!r}"
            raise ValueError(msg)
        # Also where a link leads: one named otherwise must not open the git folder.
        if any(map(names_git_dir, candidate.relative_to(self._root).parts)):
            msg = f"Path escapes allowed workspace boundary: {rel_path!r}"
            raise ValueError(msg)
        return candidate

    def _read_resolved(self, target: Path, rel_path: str, max_bytes: int) -> bytes:
        """Read a path already resolved, refusing a link put there since."""
        if target.stat().st_size > max_bytes:
            msg = f"File exceeds max_file_bytes ({max_bytes}): {rel_path!r}"
            raise PayloadTooLargeError(msg)
        return read_file(self._root, target.relative_to(self._root).as_posix())

    def read_file(self, rel_path: str) -> dict[str, Any]:
        """Read a UTF-8 text file safely inside the workspace root."""
        target = self.resolve_safe_path(rel_path)
        if not target.is_file():
            msg = f"File not found: {rel_path!r}"
            raise FileNotFoundError(msg)
        stat = target.stat()
        raw = self._read_resolved(target, rel_path, self._max_file_bytes)
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            msg = f"File is not valid UTF-8 text: {rel_path!r}"
            raise ValueError(msg) from exc
        rel = target.relative_to(self._root).as_posix()
        return {
            "path": rel,
            "content": content,
            "size": len(raw),
            "mtime_ns": stat.st_mtime_ns,
            "encoding": "utf-8",
        }
