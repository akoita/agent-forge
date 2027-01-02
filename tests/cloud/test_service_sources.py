"""Source materialization for hosted runs: archives, links, local paths and GCS.

The archive a hosted run receives is caller-controlled input, so these tests
build hostile archives and assert a clean 400 ``source_fetch_failed``.
"""

from __future__ import annotations

import gzip
import io
import sys
import tarfile
import types
import zipfile
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import pytest
from fastapi import HTTPException

from agent_forge.config import ForgeConfig, ServiceSettings
from agent_forge_cloud.service import archive_limits
from agent_forge_cloud.service.models import SourceRef
from agent_forge_cloud.service.sources import RunSourceMixin

if TYPE_CHECKING:
    from pathlib import Path


class _Sources(RunSourceMixin):
    def __init__(self, root: Path) -> None:
        self._service_root = root
        self._config = ForgeConfig(service=ServiceSettings(max_source_size_bytes=100_000))


def _request(uri: str, kind: str = "local_path", archive_format: str | None = None) -> Any:
    return SimpleNamespace(source=SourceRef(kind=kind, uri=uri, archive_format=archive_format))


def _file(name: str, data: bytes = b"x") -> tuple[tarfile.TarInfo, io.BytesIO]:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, io.BytesIO(data)


def _link(name: str, target: str, kind: bytes = tarfile.SYMTYPE) -> tuple[tarfile.TarInfo, None]:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = target
    return info, None


def _tar(path: Path, *members: tuple[tarfile.TarInfo, io.BytesIO | None]) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        for info, data in members:
            archive.addfile(info, data)
    return path


def _zip(path: Path, **files: str) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return path


def _files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def _fetch_error(exc: pytest.ExceptionInfo[HTTPException]) -> str:
    assert exc.value.status_code == 400
    error = exc.value.detail["error"]
    assert error["code"] == "source_fetch_failed"
    assert error["retryable"] is False
    return str(error["message"])


@pytest.fixture
def sources(tmp_path: Path) -> _Sources:
    return _Sources(tmp_path / "service")


# ── Archive format selection ────────────────────────────────────────────


@pytest.mark.parametrize("name", ["bundle.tar.gz", "bundle.tgz"])
def test_tar_gz_by_file_name(sources: _Sources, tmp_path: Path, name: str) -> None:
    archive = _tar(tmp_path / name, _file("pkg/a.py", b"print(1)\n"))
    root = sources._materialize_source("r1", _request(str(archive)))
    assert _files(root) == ["a.py"]
    assert (root / "a.py").read_bytes() == b"print(1)\n"


def test_archive_uri_honors_tar_gz_format(sources: _Sources, tmp_path: Path) -> None:
    # Before #585 every archive_uri was opened as a zip, so tar.gz bundles failed.
    archive = _tar(tmp_path / "bundle.bin", _file("a.py"))
    request = _request(str(archive), kind="archive_uri", archive_format="tar.gz")
    assert _files(sources._materialize_source("r1", request)) == ["a.py"]


def test_archive_uri_without_format_defaults_to_zip(sources: _Sources, tmp_path: Path) -> None:
    archive = _zip(tmp_path / "bundle.bin", **{"a.py": "x"})
    root = sources._materialize_source("r1", _request(str(archive), kind="archive_uri"))
    assert _files(root) == ["a.py"]


def test_zip_drops_macosx_folder_and_unwraps_single_root(sources: _Sources, tmp_path: Path) -> None:
    archive = _zip(tmp_path / "b.zip", **{"proj/src/a.py": "x", "__MACOSX/._a.py": "junk"})
    root = sources._materialize_source("r1", _request(str(archive)))
    assert root.name == "proj"
    assert _files(root) == ["src/a.py"]


# ── Hostile archives ────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["../evil.py", "pkg/../../evil.py", "/tmp/evil.py"])
def test_zip_entry_cannot_escape(sources: _Sources, tmp_path: Path, name: str) -> None:
    archive = _zip(tmp_path / "b.zip", **{name: "x"})
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(archive)))
    assert "escapes destination" in _fetch_error(exc)
    assert not (tmp_path / "evil.py").exists()


@pytest.mark.parametrize("name", ["../evil.py", "/tmp/evil.py"])
def test_tar_entry_cannot_escape(sources: _Sources, tmp_path: Path, name: str) -> None:
    archive = _tar(tmp_path / "b.tar.gz", _file(name))
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(archive)))
    assert "escapes destination" in _fetch_error(exc)


@pytest.mark.parametrize(
    ("target", "kind"),
    [
        ("/etc/passwd", tarfile.SYMTYPE),
        ("../../../etc/passwd", tarfile.SYMTYPE),
        ("/etc/passwd", tarfile.LNKTYPE),
        ("../outside", tarfile.LNKTYPE),
    ],
)
def test_tar_link_cannot_escape(
    sources: _Sources, tmp_path: Path, target: str, kind: bytes
) -> None:
    archive = _tar(tmp_path / "b.tar.gz", _file("pkg/a.py"), _link("pkg/l", target, kind))
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(archive)))
    assert "link escapes destination" in _fetch_error(exc)


def test_tar_link_inside_is_copied_not_linked(sources: _Sources, tmp_path: Path) -> None:
    archive = _tar(tmp_path / "b.tar.gz", _file("pkg/a.py", b"A"), _link("pkg/l.py", "a.py"))
    root = sources._materialize_source("r1", _request(str(archive)))
    assert not (root / "l.py").is_symlink()
    assert (root / "l.py").read_bytes() == b"A"


def test_tar_link_to_missing_member_is_a_fetch_error(sources: _Sources, tmp_path: Path) -> None:
    archive = _tar(tmp_path / "b.tar.gz", _file("pkg/a.py"), _link("pkg/l.py", "gone.py"))
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(archive)))
    assert "link target is missing" in _fetch_error(exc)


def test_tar_skips_special_files(sources: _Sources, tmp_path: Path) -> None:
    fifo = tarfile.TarInfo("pkg/pipe")
    fifo.type = tarfile.FIFOTYPE
    archive = _tar(tmp_path / "b.tar.gz", _file("pkg/a.py"), (fifo, None))
    root = sources._materialize_source("r1", _request(str(archive)))
    assert _files(root) == ["a.py"]
    assert not (root / "pipe").exists()


@pytest.mark.parametrize(("name", "fmt"), [("b.zip", "zip"), ("b.tar.gz", "tar.gz")])
def test_corrupt_archive_is_a_fetch_error(
    sources: _Sources, tmp_path: Path, name: str, fmt: str
) -> None:
    archive = tmp_path / name
    archive.write_bytes(b"not an archive")
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(archive)))
    assert f"cannot read {fmt} source archive" in _fetch_error(exc)


# ── Local paths and single files ────────────────────────────────────────


def test_directory_is_copied(sources: _Sources, tmp_path: Path) -> None:
    src = tmp_path / "repo"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "a.py").write_text("x")
    root = sources._materialize_source("r1", _request(f"file://{src}"))
    assert _files(root) == ["pkg/a.py"]
    (root / "pkg" / "a.py").write_text("changed")
    assert (src / "pkg" / "a.py").read_text() == "x"


def test_single_contract_file(sources: _Sources, tmp_path: Path) -> None:
    src = tmp_path / "Vault.sol"
    src.write_text("contract Vault {}\n")
    root = sources._materialize_source("r1", _request(str(src)))
    assert _files(root) == ["Vault.sol"]


def test_unknown_single_file_is_refused(sources: _Sources, tmp_path: Path) -> None:
    src = tmp_path / "notes.txt"
    src.write_text("x")
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(src)))
    assert "unsupported local source material" in str(exc.value.detail)


@pytest.mark.parametrize("uri", ["https://example.com/b.zip", "s3://bucket/b.zip"])
def test_unsupported_scheme(sources: _Sources, uri: str) -> None:
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(uri))
    assert "only local, file://, and gs://" in _fetch_error(exc)


def test_local_source_size(sources: _Sources, tmp_path: Path) -> None:
    src = tmp_path / "repo"
    src.mkdir()
    (src / "a").write_bytes(b"12345")
    (src / "b").write_bytes(b"678")
    assert sources._source_size_bytes(str(src)) == 8
    assert sources._source_size_bytes(str(src / "a")) == 5


# ── GCS ─────────────────────────────────────────────────────────────────


class _NotFoundError(Exception):
    pass


class _GoogleAPIError(Exception):
    pass


@pytest.fixture
def fake_gcs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Install a stub ``google.cloud.storage`` that serves files from a dict."""
    state: dict[str, Any] = {"objects": {}, "error": None}

    class _Blob:
        def __init__(self, name: str) -> None:
            self.name = name
            data = state["objects"].get(name)
            self.size = None if data is None else len(data)

        def download_to_filename(self, filename: str) -> None:
            if state["error"] is not None:
                raise state["error"]
            if self.name not in state["objects"]:
                raise _NotFoundError(self.name)
            with open(filename, "wb") as fh:
                fh.write(state["objects"][self.name])

    class _Bucket:
        def __init__(self, name: str) -> None:
            state["bucket"] = name

        def blob(self, name: str) -> _Blob:
            return _Blob(name)

        def get_blob(self, name: str) -> _Blob | None:
            return _Blob(name) if name in state["objects"] else None

    class _Client:
        def bucket(self, name: str) -> _Bucket:
            return _Bucket(name)

    storage = types.ModuleType("google.cloud.storage")
    storage.Client = _Client  # type: ignore[attr-defined]
    exceptions = types.ModuleType("google.api_core.exceptions")
    exceptions.NotFound = _NotFoundError  # type: ignore[attr-defined]
    exceptions.GoogleAPIError = _GoogleAPIError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "google.cloud.storage", storage)
    monkeypatch.setitem(sys.modules, "google.api_core.exceptions", exceptions)
    return state


def test_gcs_tar_gz_is_downloaded_and_extracted(
    sources: _Sources, tmp_path: Path, fake_gcs: dict[str, Any]
) -> None:
    archive = _tar(tmp_path / "local.tar.gz", _file("pkg/a.py", b"A"))
    fake_gcs["objects"]["bundles/b.tar.gz"] = archive.read_bytes()
    root = sources._materialize_source("r1", _request("gs://bkt/bundles/b.tar.gz"))
    assert fake_gcs["bucket"] == "bkt"
    assert (root / "a.py").read_bytes() == b"A"


def test_gcs_size(sources: _Sources, fake_gcs: dict[str, Any]) -> None:
    fake_gcs["objects"]["b.zip"] = b"123"
    assert sources._source_size_bytes("gs://bkt/b.zip") == 3


def test_gcs_size_of_missing_object(sources: _Sources, fake_gcs: dict[str, Any]) -> None:
    with pytest.raises(HTTPException) as exc:
        sources._source_size_bytes("gs://bkt/missing.zip")
    assert "GCS object not found" in _fetch_error(exc)


def test_gcs_download_of_missing_object(sources: _Sources, fake_gcs: dict[str, Any]) -> None:
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request("gs://bkt/missing.zip"))
    assert "GCS object not found" in _fetch_error(exc)


def test_gcs_api_error(sources: _Sources, fake_gcs: dict[str, Any]) -> None:
    fake_gcs["objects"]["b.zip"] = b"x"
    fake_gcs["error"] = _GoogleAPIError("quota")
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request("gs://bkt/b.zip"))
    assert "failed to download GCS source" in _fetch_error(exc)


def test_gcs_download_stays_in_the_download_folder(
    sources: _Sources, tmp_path: Path, fake_gcs: dict[str, Any]
) -> None:
    fake_gcs["objects"]["../../escape.zip"] = b"x"
    path = sources._download_gcs_uri(urlparse("gs://bkt/../../escape.zip"), tmp_path / "dl")
    assert path == (tmp_path / "dl" / "escape.zip").resolve()


@pytest.mark.parametrize("uri", ["gs://bkt", "gs://bkt/", "gs:///obj.zip"])
def test_invalid_gcs_uri(sources: _Sources, uri: str) -> None:
    with pytest.raises(HTTPException) as exc:
        sources._parse_gcs_uri(urlparse(uri))
    assert "invalid GCS source URI" in _fetch_error(exc)


def test_gcs_without_the_extra_installed(
    sources: _Sources, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "google.cloud.storage", None)
    with pytest.raises(HTTPException) as exc:
        sources._source_size_bytes("gs://bkt/b.zip")
    assert "agent-forge[gcs]" in _fetch_error(exc)
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request("gs://bkt/b.zip"))
    assert "agent-forge[gcs]" in _fetch_error(exc)


# ── What an archive may unpack to ───────────────────────────────────────


def _nothing_left(sources: _Sources) -> bool:
    return not (sources._service_root / "sources" / "r1").exists()


def test_an_archive_that_unpacks_to_too_much_is_refused(sources: _Sources, tmp_path: Path) -> None:
    big = "0" * 60_000
    archive = _zip(tmp_path / "b.zip", **{"a.txt": big, "b.txt": big})
    assert archive.stat().st_size < 1000
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(archive)))
    assert "unpacks to more than 100000 bytes" in _fetch_error(exc)
    assert _nothing_left(sources)


@pytest.mark.parametrize("link", [False, True])
def test_a_tar_that_unpacks_to_too_much_is_refused(
    sources: _Sources, tmp_path: Path, link: bool
) -> None:
    # A link is copied, so it counts as much as the file it names.
    second = _link("b.txt", "a.txt") if link else _file("b.txt", b"0" * 60_000)
    archive = _tar(tmp_path / "b.tar.gz", _file("a.txt", b"0" * 60_000), second)
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(archive)))
    assert "unpacks to more than 100000 bytes" in _fetch_error(exc)
    assert _nothing_left(sources)


@pytest.mark.parametrize("name", ["b.zip", "b.tar.gz"])
def test_an_archive_with_too_many_entries_is_refused(
    sources: _Sources, tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive_limits, "MAX_ENTRIES", 2)
    names = ["a", "b", "c"]
    if name.endswith(".zip"):
        archive = _zip(tmp_path / name, **dict.fromkeys(names, "x"))
    else:
        archive = _tar(tmp_path / name, *(_file(n) for n in names))
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(archive)))
    assert "more than 2 entries" in _fetch_error(exc)
    assert _nothing_left(sources)


@pytest.mark.parametrize("kind", [tarfile.REGTYPE, tarfile.XHDTYPE, tarfile.GNUTYPE_LONGNAME])
def test_listing_a_tar_stops_at_the_limit(
    sources: _Sources, tmp_path: Path, kind: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive_limits, "_HEADER_BYTES", 10_000)
    info = tarfile.TarInfo("a")
    info.type, info.size = kind, 5_000_000
    path = tmp_path / "b.tar.gz"
    with gzip.open(path, "wb") as handle:
        handle.write(info.tobuf() + b"0" * info.size)
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(path)))
    assert "unpacks to more than 100000 bytes" in _fetch_error(exc)


def test_an_archive_at_the_limit_is_accepted(sources: _Sources, tmp_path: Path) -> None:
    archive = _tar(tmp_path / "b.tar.gz", _file("a.txt", b"0" * 100_000))
    root = sources._materialize_source("r1", _request(str(archive)))
    assert (root / "a.txt").stat().st_size == 100_000


def test_an_archive_whose_last_entry_is_encrypted_leaves_nothing(
    sources: _Sources, tmp_path: Path
) -> None:
    path = tmp_path / "b.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("a.txt", "0" * 50_000)
        archive.writestr("b.txt", "x")
        archive.filelist[-1].flag_bits |= 0x1
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(path)))
    assert "encrypted" in _fetch_error(exc)
    assert _nothing_left(sources)


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_other_compression_methods_are_refused_before_the_entry_is_opened(
    sources: _Sources, tmp_path: Path, method: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "b.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("a.txt", "0" * 50_000, compress_type=method)
    opened: list[object] = []
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda _self, member: opened.append(member))
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(path)))
    assert "a.txt is compressed in a way this service does not accept" in _fetch_error(exc)
    assert opened == []
    assert _nothing_left(sources)


def test_stored_entries_are_accepted(sources: _Sources, tmp_path: Path) -> None:
    path = tmp_path / "b.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("a.txt", "x")
    root = sources._materialize_source("r1", _request(str(path)))
    assert _files(root) == ["a.txt"]


def test_a_tar_with_a_long_chain_of_name_headers_leaves_nothing(
    sources: _Sources, tmp_path: Path
) -> None:
    info = tarfile.TarInfo("a")
    info.type = tarfile.GNUTYPE_LONGNAME
    path = tmp_path / "b.tar.gz"
    with gzip.open(path, "wb") as handle:
        handle.write(info.tobuf() * (sys.getrecursionlimit() + 100))
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(str(path)))
    _fetch_error(exc)
    assert _nothing_left(sources)


@pytest.mark.parametrize("name", ["b.zip", "b.bin"])
def test_a_refused_download_leaves_nothing(
    sources: _Sources, fake_gcs: dict[str, Any], name: str
) -> None:
    fake_gcs["objects"][name] = b"not an archive"
    with pytest.raises(HTTPException) as exc:
        sources._materialize_source("r1", _request(f"gs://bkt/{name}"))
    _fetch_error(exc)
    assert _nothing_left(sources)


def test_an_unexpected_failure_leaves_nothing(sources: _Sources, fake_gcs: dict[str, Any]) -> None:
    fake_gcs["error"] = ValueError("broken client")
    with pytest.raises(ValueError, match="broken client"):
        sources._materialize_source("r1", _request("gs://bkt/b.zip"))
    assert _nothing_left(sources)
