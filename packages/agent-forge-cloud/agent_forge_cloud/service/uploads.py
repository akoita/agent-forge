"""Sources a client uploads, so a run never needs a path on the server.

A client posts a ``tar.gz`` of its committed files and gets an ``upload://``
address that only it can use. The archive is caller-controlled input: it is
bounded while it arrives and again while it unpacks, and it can never bring a
``.git`` folder, because git runs programs named in a repository's own config.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
import time
import uuid
import zlib
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from agent_forge.host_git import isolated_git_env, safe_git_argv

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

UPLOAD_SCHEME = "upload://"
#: How long an upload waits for the run that uses it.
UPLOAD_TTL_SECONDS = 3600
#: How many uploads one client may have waiting.
MAX_PENDING_UPLOADS = 10
MAX_UPLOAD_FILES = 50_000
_UPLOAD_ID = re.compile(r"src_[0-9a-f]{32}")
_SUFFIX = ".tar.gz"


class UploadError(ValueError):
    """The upload cannot be used; the message is safe to show the client."""


class UploadTooLargeError(UploadError):
    """The upload is over the service's size limit."""


class TooManyUploadsError(UploadError):
    """The client has too many uploads waiting for a run."""


class _BoundedReader(io.RawIOBase):
    """Read a gzip stream, refusing to unpack more than *limit* bytes."""

    def __init__(self, raw: io.BufferedIOBase, limit: int) -> None:
        self._raw = raw
        self._left = limit
        self._limit = limit

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        ask = self._left + 1 if size is None or size < 0 else min(size, self._left + 1)
        data = self._raw.read(ask)
        self._left -= len(data)
        if self._left < 0:
            msg = f"the archive unpacks to more than {self._limit} bytes"
            raise UploadTooLargeError(msg)
        return data


class UploadStore:
    """Uploaded archives on disk, in one folder per client."""

    def __init__(self, root: Path, *, max_bytes: int) -> None:
        self._root = root
        self._max_bytes = max_bytes

    def _client_folder(self, owner: str) -> Path:
        # A client's name is free text, so it never becomes a path.
        return self._root / hashlib.sha256(owner.encode()).hexdigest()[:32]

    async def save(self, owner: str, chunks: AsyncIterator[bytes]) -> tuple[str, int, str]:
        """Store the archive *owner* sends; return its address, size and SHA-256.

        Raises:
            UploadTooLargeError: It is over the size limit.
            TooManyUploadsError: *owner* has too many uploads waiting.
            UploadError: It is empty.
        """
        self.remove_expired()
        folder = self._client_folder(owner)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Partial files count too, or parallel uploads would pass the limit.
        if sum(1 for _ in folder.iterdir()) >= MAX_PENDING_UPLOADS:
            msg = f"{MAX_PENDING_UPLOADS} uploads are already waiting for a run"
            raise TooManyUploadsError(msg)
        upload_id = f"src_{uuid.uuid4().hex}"
        draft = folder / f"{upload_id}.part"
        digest = hashlib.sha256()
        size = 0
        try:
            with draft.open("xb") as file:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > self._max_bytes:
                        msg = f"the upload is over the {self._max_bytes} byte limit"
                        raise UploadTooLargeError(msg)
                    digest.update(chunk)
                    file.write(chunk)
            if not size:
                msg = "the upload is empty"
                raise UploadError(msg)
            draft.replace(folder / f"{upload_id}{_SUFFIX}")
        except BaseException:
            draft.unlink(missing_ok=True)
            raise
        return f"{UPLOAD_SCHEME}{upload_id}", size, digest.hexdigest()

    def unpack(self, owner: str, uri: str, destination: Path) -> None:
        """Unpack *owner*'s upload into *destination* and commit it there.

        The commit is what the run's patch is made against. Every file is in it,
        also one the project's ``.gitignore`` names.

        Raises:
            UploadError: The address is unknown, or the archive is refused.
        """
        upload_id = uri.removeprefix(UPLOAD_SCHEME)
        archive = self._client_folder(owner) / f"{upload_id}{_SUFFIX}"
        if (
            not uri.startswith(UPLOAD_SCHEME)
            or not _UPLOAD_ID.fullmatch(upload_id)
            or not archive.is_file()
        ):
            msg = "unknown or expired upload; upload the source again"
            raise UploadError(msg)
        destination.mkdir(parents=True)
        try:
            unpack_source(archive, destination, max_bytes=self._max_bytes)
            _commit_all(destination)
        except BaseException:
            shutil.rmtree(destination, ignore_errors=True)
            raise
        archive.unlink(missing_ok=True)

    def remove_expired(self) -> None:
        """Delete uploads no run has used in time."""
        oldest = time.time() - UPLOAD_TTL_SECONDS
        for file in self._root.glob("*/src_*"):
            with contextlib.suppress(OSError):
                if file.stat().st_mtime < oldest:
                    file.unlink()


def unpack_source(archive: Path, destination: Path, *, max_bytes: int) -> None:
    """Unpack a ``tar.gz`` of source files into the empty folder *destination*.

    Raises:
        UploadError: The archive is damaged, over a limit, or has an entry that
            does not belong in a source tree.
    """
    root = destination.resolve()
    links: list[Path] = []
    try:
        with gzip.open(archive, "rb") as raw:
            bounded = _BoundedReader(raw, max_bytes)
            with tarfile.open(fileobj=bounded, mode="r|") as tar:
                for count, member in enumerate(tar):
                    if count >= MAX_UPLOAD_FILES:
                        msg = f"the archive has more than {MAX_UPLOAD_FILES} entries"
                        raise UploadError(msg)
                    _unpack_member(tar, member, root, links)
    except (tarfile.TarError, EOFError, OSError, zlib.error) as exc:
        msg = f"cannot read the archive as tar.gz: {exc}"
        raise UploadError(msg) from exc
    for link in links:
        # Checked once every link exists: one link can change where another leads.
        if not _inside(link, root):
            msg = f"the archive has a link that leaves the source: {link.relative_to(root)}"
            raise UploadError(msg)


def _unpack_member(
    tar: tarfile.TarFile, member: tarfile.TarInfo, root: Path, links: list[Path]
) -> None:
    path = PurePosixPath(member.name)
    parts = path.parts
    if not parts:
        return  # the top folder itself, "./"
    if path.is_absolute() or ".." in parts or any(part.lower() == ".git" for part in parts):
        msg = f"the archive has a path that is not allowed: {member.name}"
        raise UploadError(msg)
    target = root.joinpath(*parts)
    if not _inside(target.parent, root):
        msg = f"the archive writes through a link: {member.name}"
        raise UploadError(msg)
    if member.isdir():
        target.mkdir(parents=True, exist_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if member.issym():
        if PurePosixPath(member.linkname).is_absolute():
            msg = f"the archive has a link that leaves the source: {member.name}"
            raise UploadError(msg)
        target.symlink_to(member.linkname)
        links.append(target)
        return
    data = tar.extractfile(member) if member.isreg() else None
    if data is None:
        msg = f"the archive has an entry that is not a file, folder or link: {member.name}"
        raise UploadError(msg)
    # "x": a second entry of the same name could otherwise write through a link.
    with target.open("xb") as file:
        shutil.copyfileobj(data, file)
    target.chmod(0o755 if member.mode & 0o111 else 0o644)


def _inside(path: Path, root: Path) -> bool:
    try:
        real = Path(os.path.realpath(path))
    except (OSError, ValueError):
        return False
    return real == root or root in real.parents


def _commit_all(folder: Path) -> None:
    identity = {
        "GIT_AUTHOR_NAME": "Agent Forge",
        "GIT_AUTHOR_EMAIL": "agent-forge@local",
        "GIT_COMMITTER_NAME": "Agent Forge",
        "GIT_COMMITTER_EMAIL": "agent-forge@local",
    }
    env = isolated_git_env(identity)
    for args in (
        ("init", "-q"),
        ("add", "--all", "--force"),
        ("commit", "-q", "--allow-empty", "-m", "Uploaded source"),
    ):
        done = subprocess.run(  # noqa: S603 - fixed argv on a folder this service made
            safe_git_argv(folder, *args, env=env),
            cwd=folder,
            env=env,
            capture_output=True,
            timeout=60,
            check=False,
        )
        if done.returncode != 0:
            detail = done.stderr.decode(errors="replace").strip()
            msg = f"cannot prepare the source: git {args[0]} failed: {detail}"
            raise UploadError(msg)
