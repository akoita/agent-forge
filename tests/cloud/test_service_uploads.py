"""Uploaded sources: what the service accepts, who may use them, and for how long.

An upload is caller-controlled input, so most tests build a hostile archive.
"""

from __future__ import annotations

import gzip
import io
import os
import subprocess
import tarfile
import time
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from agent_forge.config import load_config
from agent_forge_cloud.service import uploads
from agent_forge_cloud.service.app import create_app
from agent_forge_cloud.service.submission import apply_to, pack_last_commit
from agent_forge_cloud.service.uploads import (
    UploadError,
    UploadStore,
    UploadTooLargeError,
    unpack_source,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator
    from pathlib import Path

LIMIT = 200_000


def _entry(name: str, data: bytes = b"x", **fields: Any) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    for field, value in fields.items():
        setattr(info, field, value)
    return info, data


def _link(name: str, target: str, kind: bytes = tarfile.SYMTYPE) -> tuple[tarfile.TarInfo, bytes]:
    return _entry(name, b"", type=kind, linkname=target)


def _archive(*entries: tuple[tarfile.TarInfo, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for info, data in entries:
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _unpack(tmp_path: Path, archive: bytes) -> Path:
    file = tmp_path / "source.tar.gz"
    file.write_bytes(archive)
    folder = tmp_path / "out" / "repo"
    folder.mkdir(parents=True)
    unpack_source(file, folder, max_bytes=LIMIT)
    return folder


async def _chunks(*data: bytes) -> AsyncIterator[bytes]:
    for chunk in data:
        yield chunk


def test_files_modes_and_inner_links_are_kept(tmp_path: Path) -> None:
    folder = _unpack(
        tmp_path,
        _archive(
            _entry("run.sh", b"hi", mode=0o4755),
            _entry("src/app.py", b"code"),
            _link("current", "src"),
        ),
    )

    assert (folder / "run.sh").stat().st_mode & 0o7777 == 0o755
    assert (folder / "current" / "app.py").read_bytes() == b"code"


@pytest.mark.parametrize(
    "entries",
    [
        pytest.param([_entry("../evil")], id="parent path"),
        pytest.param([_entry("/evil")], id="absolute path"),
        pytest.param([_entry(".git/config")], id="git settings"),
        pytest.param([_entry("sub/.GIT/config")], id="inner git settings, other case"),
        pytest.param([_link("a", "/etc")], id="absolute link"),
        pytest.param([_link("a", "../..")], id="link out"),
        pytest.param([_link("a", ".."), _entry("a/evil")], id="write through a link"),
        pytest.param([_link("a", "../evil"), _entry("a")], id="same name as a link"),
        pytest.param([_link("x", "p/p/p/../../../.."), _link("p", ".")], id="links that combine"),
        pytest.param([_entry("f"), _link("h", "f", tarfile.LNKTYPE)], id="hard link"),
        pytest.param([_entry("pipe", b"", type=tarfile.FIFOTYPE)], id="pipe"),
        pytest.param([_entry("big", b"0" * (LIMIT + 1))], id="unpacks over the limit"),
    ],
)
def test_an_archive_that_is_not_a_source_tree_is_refused(
    tmp_path: Path, entries: list[tuple[tarfile.TarInfo, bytes]]
) -> None:
    with pytest.raises(UploadError):
        _unpack(tmp_path, _archive(*entries))

    assert not list(tmp_path.rglob("evil"))


def test_too_many_entries_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uploads, "MAX_UPLOAD_FILES", 2)
    with pytest.raises(UploadError, match="more than 2 entries"):
        _unpack(tmp_path, _archive(*(_entry(str(n)) for n in range(3))))


@pytest.mark.parametrize(
    "data", [b"not gzip", gzip.compress(b"not tar"), _archive(_entry("a"))[:40]]
)
def test_a_damaged_archive_is_refused(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(UploadError, match="cannot read the archive"):
        _unpack(tmp_path, data)


async def test_an_upload_belongs_to_one_client_and_is_used_once(tmp_path: Path) -> None:
    store = UploadStore(tmp_path / "uploads", max_bytes=LIMIT)
    archive = _archive(_entry("app.py"), _entry(".gitignore", b"*.log"), _entry("kept.log"))
    uri, size, _ = await store.save("../alice", _chunks(archive[:10], archive[10:]))
    assert size == len(archive)
    assert list(tmp_path.iterdir()) == [tmp_path / "uploads"]

    with pytest.raises(UploadError, match="unknown or expired"):
        store.unpack("bob", uri, tmp_path / "bob")
    store.unpack("../alice", uri, tmp_path / "alice")

    tracked = subprocess.run(
        ["git", "ls-files"],  # noqa: S607
        cwd=tmp_path / "alice",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert tracked == [".gitignore", "app.py", "kept.log"]
    with pytest.raises(UploadError, match="unknown or expired"):
        store.unpack("../alice", uri, tmp_path / "again")


@pytest.mark.parametrize("uri", ["upload://../../x", "/etc", "upload://", "file:///etc"])
def test_only_an_upload_address_is_accepted(tmp_path: Path, uri: str) -> None:
    with pytest.raises(UploadError, match="unknown or expired"):
        UploadStore(tmp_path, max_bytes=LIMIT).unpack("a", uri, tmp_path / "out")


async def test_limits_and_expiry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = UploadStore(tmp_path, max_bytes=5)
    with pytest.raises(UploadTooLargeError):
        await store.save("a", _chunks(b"123", b"456"))
    with pytest.raises(UploadError, match="empty"):
        await store.save("a", _chunks())
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]

    monkeypatch.setattr(uploads, "MAX_PENDING_UPLOADS", 1)
    await store.save("a", _chunks(b"1"))
    with pytest.raises(uploads.TooManyUploadsError):
        await store.save("a", _chunks(b"1"))
    await store.save("b", _chunks(b"1"))

    old = time.time() - uploads.UPLOAD_TTL_SECONDS - 1
    for file in tmp_path.rglob("src_*"):
        os.utime(file, (old, old))
    store.remove_expired()
    assert not list(tmp_path.rglob("src_*"))


@pytest.fixture
def http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    clients = tmp_path / "clients.toml"
    clients.write_text(
        "".join(
            f'[clients.{name}]\napi_key_env = "KEY_{name}"\nallowed_profiles = ["thorough"]\n'
            f'allowed_report_schemas = []\nallowed_source_kinds = ["{kind}"]\n'
            for name, kind in [("one", "upload"), ("two", "upload"), ("paths", "local_path")]
        )
    )
    for name in ("one", "two", "paths"):
        monkeypatch.setenv(f"KEY_{name}", f"key-{name}")
    config = load_config()
    config.service.auth_enabled = True
    config.service.clients_path = str(clients)
    config.service.max_source_size_bytes = LIMIT
    app = create_app(service_root=tmp_path / "service", runs_dir=tmp_path / "runs", config=config)
    with TestClient(app) as client:
        yield client


def _key(name: str) -> dict[str, str]:
    return {"X-Agent-Forge-API-Key": f"key-{name}"}


def _run(uri: str) -> dict[str, Any]:
    return {
        "schema_version": "agent-forge-run-request-v1",
        "client": {"name": "test", "request_id": "1"},
        "profile": {"id": "thorough"},
        "task": {"instruction": "x", "verify_command": "true"},
        "source": {"kind": "upload", "uri": uri},
    }


def test_the_api_checks_the_key_the_policy_and_the_owner(http: TestClient) -> None:
    archive = _archive(_entry("app.py"))

    assert http.post("/v1/sources", content=archive).status_code == 401
    assert http.post("/v1/sources", content=archive, headers=_key("paths")).status_code == 403
    too_big = http.post("/v1/sources", content=b"0" * (LIMIT + 1), headers=_key("one"))
    assert too_big.status_code == 413

    uploaded = http.post("/v1/sources", content=archive, headers=_key("one"))
    assert uploaded.status_code == 201
    uri = uploaded.json()["uri"]
    theirs = http.post("/v1/runs", json=_run(uri), headers=_key("two"))
    assert theirs.status_code == 400
    assert "unknown or expired upload" in theirs.json()["detail"]["error"]["message"]
    assert http.post("/v1/runs", json=_run(uri), headers=_key("one")).status_code == 202


def test_the_last_commit_is_packed_and_a_patch_comes_back(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    (repo / "app.py").write_text("old\n")

    def git(*args: str) -> bytes:
        who = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        return subprocess.run(  # noqa: S603
            ["git", *who, *args],  # noqa: S607
            cwd=repo,
            capture_output=True,
            check=True,
        ).stdout

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "first")
    (repo / "app.py").write_text("new\n")
    patch = git("diff")

    folder = _unpack(tmp_path, pack_last_commit(repo / "sub"))
    assert (folder / "app.py").read_text() == "old\n"

    git("checkout", "-q", "app.py")
    apply_to(repo / "sub", patch)
    assert (repo / "app.py").read_text() == "new\n"
