"""Host package caches shown in the sandbox home (dogfood on a Quarkus project)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.host_cache_view import build_cache_view, link_host_caches

if TYPE_CHECKING:
    import pytest


def _host_cache(root: Path) -> Path:
    cache = root / "cache"
    (cache / "org" / "lib" / "1.0").mkdir(parents=True)
    (cache / "org" / "lib" / "1.0" / "lib-1.0.jar").write_bytes(b"jar")
    (cache / "top.txt").write_text("x", encoding="utf-8")
    return cache


def test_view_links_large_files_and_keeps_folders_writable(tmp_path: Path) -> None:
    cache = _host_cache(tmp_path)
    view = tmp_path / "home" / ".m2" / "repository"

    assert build_cache_view(cache, view, copy_max_bytes=2) is True

    jar = view / "org" / "lib" / "1.0" / "lib-1.0.jar"
    assert jar.is_symlink()
    assert jar.readlink() == cache / "org" / "lib" / "1.0" / "lib-1.0.jar"
    assert jar.read_bytes() == b"jar"
    folder = view / "org" / "lib" / "1.0"
    assert folder.is_dir() and not folder.is_symlink()
    (folder / "new.pom").write_text("downloaded", encoding="utf-8")
    assert not (cache / "org" / "lib" / "1.0" / "new.pom").exists()


def test_small_files_are_private_copies_a_tool_can_rewrite(tmp_path: Path) -> None:
    # Petstore run 2: Maven rewrites .meta/resolver-status.properties in place,
    # and a symlink into the read-only host cache failed with EROFS.
    cache = _host_cache(tmp_path)
    (cache / ".meta").mkdir()
    status = cache / ".meta" / "resolver-status.properties"
    status.write_text("old", encoding="utf-8")
    status.chmod(0o444)
    view = tmp_path / "view"

    assert build_cache_view(cache, view) is True

    copy = view / ".meta" / "resolver-status.properties"
    assert not copy.is_symlink()
    copy.chmod(0o644)
    copy.write_text("new", encoding="utf-8")
    assert status.read_text(encoding="utf-8") == "old"


def test_copies_stop_at_the_budget_and_link_the_rest(tmp_path: Path) -> None:
    cache = _host_cache(tmp_path)
    view = tmp_path / "view"

    assert build_cache_view(cache, view, copy_budget=3) is True

    copied = [p for p in (view / "org" / "lib" / "1.0" / "lib-1.0.jar", view / "top.txt")]
    assert sum(not p.is_symlink() for p in copied) == 1
    assert all(p.read_bytes() for p in copied)


def test_view_is_skipped_when_too_large_missing_or_already_there(tmp_path: Path) -> None:
    cache = _host_cache(tmp_path)
    assert build_cache_view(cache, tmp_path / "big", max_files=1) is False
    assert not (tmp_path / "big" / "top.txt").exists()
    assert build_cache_view(tmp_path / "missing", tmp_path / "v") is False
    (tmp_path / "taken").mkdir()
    assert build_cache_view(cache, tmp_path / "taken") is False


def test_link_host_caches_names_the_views_built(tmp_path: Path) -> None:
    host_home = tmp_path / "host"
    repo = host_home / ".m2" / "repository"
    repo.mkdir(parents=True)
    (repo / "a.jar").write_bytes(b"a" * 20_000)
    (host_home / ".m2" / "settings.xml").write_text("<settings/>", encoding="utf-8")
    sandbox_home = tmp_path / "sandbox"

    assert link_host_caches(sandbox_home, host_home) == frozenset({".m2/repository"})
    assert (sandbox_home / ".m2" / "repository" / "a.jar").is_symlink()
    # Only the artifact cache: settings.xml can hold credentials (#636).
    assert not (sandbox_home / ".m2" / "settings.xml").exists()
    assert link_host_caches(tmp_path / "empty", tmp_path / "nohome") == frozenset()


async def test_offline_bwrap_home_holds_the_view_and_drops_the_maven_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_forge.sandbox.bwrap import BwrapSandbox

    fake_home = tmp_path / "home"
    (fake_home / ".m2" / "repository").mkdir(parents=True)
    (fake_home / ".m2" / "repository" / "a.jar").write_bytes(b"a" * 20_000)
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda _cls: fake_home))
    with (
        patch("agent_forge.sandbox.bwrap.platform.system", return_value="Linux"),
        patch("agent_forge.sandbox.bwrap.shutil.which", return_value="/usr/bin/bwrap"),
    ):
        sandbox = BwrapSandbox()
        await sandbox.start(str(repo), SandboxConfig(backend="bwrap", network_mode="off"))
        argv = sandbox._build_bwrap_argv("mvn -q test", seccomp_fd=9)
        env_vars = sandbox._build_env_vars()

    home_dir = sandbox._home_dir
    assert home_dir is not None
    index = argv.index(home_dir)
    assert argv[index - 1 : index + 2] == ["--bind", home_dir, "/tmp/home"]
    assert argv.index("--tmpfs") < index
    assert (Path(home_dir) / ".m2" / "repository" / "a.jar").is_symlink()
    assert env_vars["MAVEN_OPTS"] == "-Duser.home=/tmp/home"
    # The same home is kept between commands.
    sandbox._build_bwrap_argv("true", seccomp_fd=9)
    assert sandbox._home_dir == home_dir
    sandbox._cleanup_setup_cache()
    assert not Path(home_dir).exists()
