"""Request validation and source materialization (local paths, archives, GCS) for hosted runs."""

from __future__ import annotations

import importlib
import logging
import shutil
import tarfile
import zipfile
from pathlib import Path
from typing import NoReturn
from urllib.parse import ParseResult, urlparse

from fastapi import HTTPException

from agent_forge_cloud.service.archive_limits import BoundedGzip, UnpackBudget
from agent_forge_cloud.service.models import (
    ErrorResponse,
    RunError,
    RunRequest,
)
from agent_forge_cloud.service.run_record import _HostedRunState


def names_server_path(request: RunRequest) -> bool:
    """Whether the source is read from the server's own disk, whatever its kind says."""
    source = request.source
    return source.kind == "local_path" or urlparse(source.uri).scheme in {"", "file"}


_logger = logging.getLogger("agent_forge_cloud.service.app")
#: The others can unpack all they read in one call on older Python versions,
#: before any limit sees it.
_ZIP_METHODS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})


class RunSourceMixin(_HostedRunState):
    """Methods of :class:`HostedRunService`; see that class for state."""

    def _source_size_bytes(self, source_uri: str) -> int:
        parsed = urlparse(source_uri)
        if parsed.scheme == "gs":
            return self._gcs_source_size_bytes(parsed)
        path = self._local_path_from_uri(source_uri)
        if path.is_dir():
            return sum(child.stat().st_size for child in path.rglob("*") if child.is_file())
        return path.stat().st_size

    def _validate_request(self, request: RunRequest) -> None:
        if request.profile.id not in self._profile_registry:
            available = ", ".join(sorted(self._profile_registry)) or "(none)"
            raise HTTPException(
                status_code=400,
                detail=ErrorResponse(
                    error=RunError(
                        code="unsupported_profile",
                        message=(
                            f"unsupported profile: {request.profile.id}. Available: {available}"
                        ),
                        retryable=False,
                    )
                ).model_dump(),
            )
        if request.source.kind not in {"archive_uri", "repository_uri", "local_path"}:
            raise HTTPException(
                status_code=400,
                detail=ErrorResponse(
                    error=RunError(
                        code="unsupported_source_kind",
                        message=f"unsupported source kind: {request.source.kind}",
                        retryable=False,
                    )
                ).model_dump(),
            )

    def _materialize_source(self, run_id: str, request: RunRequest) -> Path:
        source_root = self._service_root / "sources" / run_id
        try:
            return self._materialize_into(source_root, request)
        except BaseException:
            # No run exists yet, so nothing else would remove what came out.
            shutil.rmtree(source_root, ignore_errors=True)
            raise

    def _materialize_into(self, source_root: Path, request: RunRequest) -> Path:
        source_root.mkdir(parents=True, exist_ok=True)
        uri_path = self._materialize_source_uri(request.source.uri, source_root / "_downloads")
        repo_root = source_root / "repo"

        if uri_path.is_dir():
            shutil.copytree(uri_path, repo_root)
            return repo_root

        if uri_path.suffix == ".sol":
            repo_root.mkdir(parents=True, exist_ok=True)
            shutil.copy2(uri_path, repo_root / uri_path.name)
            return repo_root

        archive_format = self._archive_format(request, uri_path)
        if archive_format is not None:
            repo_root.mkdir(parents=True, exist_ok=True)
            max_bytes = self._config.service.max_source_size_bytes
            budget = UnpackBudget(max_bytes)
            try:
                if archive_format == "zip":
                    with zipfile.ZipFile(uri_path) as archive:
                        self._extract_zip(archive, repo_root, budget)
                else:
                    with (
                        BoundedGzip(uri_path, max_bytes) as unpacked,
                        tarfile.open(fileobj=unpacked, mode="r:") as tar_archive,
                    ):
                        self._extract_tar_gz(tar_archive, repo_root, budget)
            except HTTPException:
                raise
            except Exception as exc:  # noqa: BLE001 — a caller's archive can fail in any way
                self._raise_source_fetch_failed(
                    f"cannot read {archive_format} source archive {uri_path.name}: {exc}"
                )
            return self._normalize_repo_root(repo_root)

        raise HTTPException(
            status_code=400,
            detail=ErrorResponse(
                error=RunError(
                    code="source_fetch_failed",
                    message=f"unsupported local source material: {uri_path}",
                    retryable=False,
                )
            ).model_dump(),
        )

    def _archive_format(self, request: RunRequest, uri_path: Path) -> str | None:
        """Return ``"zip"``, ``"tar.gz"`` or ``None`` for a source file.

        An explicit ``archive_format`` wins over the file name, so a
        ``tar.gz`` bundle is never opened as a zip.
        """
        if request.source.archive_format is not None:
            return request.source.archive_format
        if uri_path.suffix == ".zip":
            return "zip"
        if uri_path.suffixes[-2:] == [".tar", ".gz"] or uri_path.suffix == ".tgz":
            return "tar.gz"
        if request.source.kind == "archive_uri":
            return "zip"
        return None

    def _normalize_repo_root(self, root: Path) -> Path:
        children = [child for child in root.iterdir() if child.name != "__MACOSX"]
        if len(children) == 1 and children[0].is_dir():
            return children[0]
        return root

    def _local_path_from_uri(self, uri: str) -> Path:
        parsed = urlparse(uri)
        if parsed.scheme in {"", "file"}:
            raw_path = parsed.path if parsed.scheme == "file" else uri
            return Path(raw_path).expanduser().resolve()
        self._raise_unsupported_source_uri(uri)
        raise AssertionError("unreachable")

    def _materialize_source_uri(self, uri: str, download_root: Path) -> Path:
        parsed = urlparse(uri)
        if parsed.scheme in {"", "file"}:
            return self._local_path_from_uri(uri)
        if parsed.scheme == "gs":
            return self._download_gcs_uri(parsed, download_root)
        self._raise_unsupported_source_uri(uri)
        raise AssertionError("unreachable")

    def _gcs_source_size_bytes(self, parsed: ParseResult) -> int:
        bucket_name, object_name = self._parse_gcs_uri(parsed)
        try:
            storage = importlib.import_module("google.cloud.storage")
        except ImportError as exc:
            self._raise_source_fetch_failed(
                "gs:// URIs require google-cloud-storage support. "
                "Install with: pip install 'agent-forge[gcs]'"
            )
            raise AssertionError("unreachable") from exc

        blob = storage.Client().bucket(bucket_name).get_blob(object_name)
        if blob is None or blob.size is None:
            self._raise_source_fetch_failed(
                f"GCS object not found: gs://{bucket_name}/{object_name}"
            )
        return int(blob.size)

    def _download_gcs_uri(self, parsed: ParseResult, download_root: Path) -> Path:
        bucket_name, object_name = self._parse_gcs_uri(parsed)
        filename = Path(object_name).name
        destination = (download_root / filename).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            storage = importlib.import_module("google.cloud.storage")
            google_exceptions = importlib.import_module("google.api_core.exceptions")
        except ImportError as exc:
            self._raise_source_fetch_failed(
                "gs:// URIs require google-cloud-storage support. "
                "Install with: pip install 'agent-forge[gcs]'"
            )
            raise AssertionError("unreachable") from exc

        blob = storage.Client().bucket(bucket_name).blob(object_name)
        try:
            blob.download_to_filename(str(destination))
        except google_exceptions.NotFound:
            self._raise_source_fetch_failed(
                f"GCS object not found: gs://{bucket_name}/{object_name}"
            )
        except google_exceptions.GoogleAPIError as exc:
            self._raise_source_fetch_failed(
                f"failed to download GCS source: gs://{bucket_name}/{object_name} ({exc})"
            )
        return destination

    def _parse_gcs_uri(self, parsed: ParseResult) -> tuple[str, str]:
        bucket_name = parsed.netloc
        object_name = parsed.path.lstrip("/")
        if bucket_name and object_name:
            return bucket_name, object_name
        self._raise_source_fetch_failed(f"invalid GCS source URI: {parsed.geturl()}")
        raise AssertionError("unreachable")

    def _raise_unsupported_source_uri(self, uri: str) -> NoReturn:
        self._raise_source_fetch_failed(
            f"only local, file://, and gs:// URIs are supported in this service build: {uri}"
        )

    def _raise_source_fetch_failed(self, message: str) -> NoReturn:
        raise HTTPException(
            status_code=400,
            detail=ErrorResponse(
                error=RunError(
                    code="source_fetch_failed",
                    message=message,
                    retryable=False,
                )
            ).model_dump(),
        )

    def _extract_zip(
        self, archive: zipfile.ZipFile, destination: Path, budget: UnpackBudget
    ) -> None:
        for member in archive.infolist():
            budget.entry()
            if member.compress_type not in _ZIP_METHODS:
                self._raise_source_fetch_failed(
                    f"{member.filename} is compressed in a way this service does not accept; "
                    "use deflate or no compression"
                )
            target_path = self._safe_join(destination, member.filename)
            if member.is_dir():
                target_path.mkdir(parents=True, exist_ok=True)
                continue
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as src:
                budget.copy(src, target_path)

    def _extract_tar_gz(
        self, archive: tarfile.TarFile, destination: Path, budget: UnpackBudget
    ) -> None:
        # Counted while the list is read: a link below needs the whole list.
        for _ in archive:
            budget.entry()
        for member in archive.getmembers():
            target_path = self._safe_join(destination, member.name)
            if member.isdir():
                target_path.mkdir(parents=True, exist_ok=True)
                continue
            if member.issym() or member.islnk():
                self._check_tar_link(member, destination)
            try:
                extracted = archive.extractfile(member)
            except KeyError:
                # A link whose target is not in the archive.
                self._raise_source_fetch_failed(
                    f"archive link target is missing: {member.name} -> {member.linkname}"
                )
            if extracted is None:
                # Devices, FIFOs and other special files are not source code.
                continue
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with extracted:
                budget.copy(extracted, target_path)

    def _check_tar_link(self, member: tarfile.TarInfo, destination: Path) -> None:
        """Refuse a link entry that points outside the extraction root.

        Links are never created on disk: the target's content is copied. The
        check still refuses an escaping link, so a hostile archive fails loudly.
        """
        if Path(member.linkname).is_absolute():
            self._raise_source_fetch_failed(
                f"archive link escapes destination: {member.name} -> {member.linkname}"
            )
        base = Path(member.name).parent if member.issym() else Path()
        try:
            self._safe_join(destination, str(base / member.linkname))
        except HTTPException:
            self._raise_source_fetch_failed(
                f"archive link escapes destination: {member.name} -> {member.linkname}"
            )

    def _safe_join(self, root: Path, relative_path: str) -> Path:
        target_path = (root / relative_path).resolve()
        root_path = root.resolve()
        if root_path == target_path or root_path in target_path.parents:
            return target_path
        msg = f"archive entry escapes destination: {relative_path}"
        raise HTTPException(
            status_code=400,
            detail=ErrorResponse(
                error=RunError(
                    code="source_fetch_failed",
                    message=msg,
                    retryable=False,
                )
            ).model_dump(),
        )
