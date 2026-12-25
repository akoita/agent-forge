"""Threads build with dependencies: Maven env, registries-only network, default off (#636)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from xml.etree import ElementTree

import pytest
from waiting import polling

from agent_forge.config import PROJECT_HOST_KEYS, ForgeConfig
from agent_forge.orchestration.super_agent_work import _isolated_sandbox_config
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.jvm_env import (
    apply_maven_env,
    host_maven_repository,
    maven_opts,
    maven_settings_xml,
    write_maven_settings,
)
from agent_forge.sandbox.network_policy import resolve_egress_policy
from agent_forge.super_agent.super_threads import ThreadError, ThreadService

from .test_super_threads import _init_repo

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.super_agent.super_dispatch import DispatchRequest


def test_thread_sandbox_is_offline_by_default_whatever_the_session_allows() -> None:
    base = SandboxConfig(
        network_enabled=True,
        network_mode="open",
        allowed_egress_domains=["example.com"],
        writable_cache_mounts=True,
        published_ports=["8080:8080"],
        setup_command="curl example.com",
    )
    cfg = _isolated_sandbox_config(base)
    assert cfg.network_mode == "off"
    assert cfg.network_enabled is False
    assert cfg.allowed_egress_domains == []
    assert cfg.writable_cache_mounts is False
    assert cfg.published_ports == []
    assert cfg.setup_command == ""
    policy = resolve_egress_policy(
        cfg.network_mode, network_enabled=False, allowed_egress_domains=[], repo_path="."
    )
    assert policy is None


def test_registries_thread_sandbox_reaches_registries_only(tmp_path: Path) -> None:
    (tmp_path / "pom.xml").write_text("<project/>", encoding="utf-8")
    base = SandboxConfig(network_mode="open", allowed_egress_domains=["example.com"])
    cfg = _isolated_sandbox_config(base, "registries")
    assert cfg.network_mode == "registries"
    assert cfg.allowed_egress_domains == []
    assert cfg.writable_cache_mounts is True
    policy = resolve_egress_policy(
        cfg.network_mode,
        network_enabled=cfg.network_enabled,
        allowed_egress_domains=cfg.allowed_egress_domains,
        repo_path=tmp_path,
    )
    assert policy is not None
    assert policy.allow_any_public is False
    assert "repo.maven.apache.org" in policy.domains
    assert "example.com" not in policy.domains
    assert policy.http_methods == frozenset({"GET", "HEAD"})


def test_unknown_thread_network_means_off() -> None:
    assert _isolated_sandbox_config(SandboxConfig(), "open").network_mode == "off"


def test_project_config_cannot_open_the_thread_network() -> None:
    keys = PROJECT_HOST_KEYS["super_agent"]
    assert isinstance(keys, frozenset)
    assert "thread_network" in keys
    assert ForgeConfig().super_agent.thread_network == "off"


def test_studio_setting_is_saved_per_folder_and_reaches_the_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    repo = _init_repo(tmp_path / "repo")
    requests: list[DispatchRequest] = []

    async def workers(request: DispatchRequest) -> dict[str, list[str]]:
        requests.append(request)
        return {"ready_for_review": [], "integrated": [], "blocked": [], "failed": []}

    service = ThreadService(dispatch_fn=workers)
    assert service.settings(repo)["network"] == "off"
    with pytest.raises(ThreadError):
        service.update_settings(repo, verify_command=None, network="open")
    service.update_settings(repo, verify_command=None, network="registries")
    assert ThreadService().settings(repo)["network"] == "registries"

    async def scenario() -> None:
        await service.start_thread(repo, title="Build", instructions="Run the tests.")
        for _ in polling():
            if requests:
                break
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert requests[0].network == "registries"


def test_maven_settings_name_the_proxy_for_http_and_https() -> None:
    xml = maven_settings_xml("http://af:s3cr%40t&x@127.0.0.1:4321")
    root = ElementTree.fromstring(xml)  # noqa: S314 - our own generated text
    proxies = root.findall("./proxies/proxy")
    assert [p.findtext("protocol") for p in proxies] == ["https", "http"]
    for proxy in proxies:
        assert proxy.findtext("host") == "127.0.0.1"
        assert proxy.findtext("port") == "4321"
        assert proxy.findtext("username") == "af"
        assert proxy.findtext("password") == "s3cr@t&x"


def test_maven_settings_file_is_private(tmp_path: Path) -> None:
    assert write_maven_settings(tmp_path, "http://af:tok@127.0.0.1:1")
    target = tmp_path / ".m2" / "settings.xml"
    assert target.stat().st_mode & 0o777 == 0o600


def test_maven_settings_follow_no_link_a_command_left(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "settings.xml").write_text("mine", encoding="utf-8")
    proxy = "http://af:tok@127.0.0.1:1"

    file_link = tmp_path / "a"
    (file_link / ".m2").mkdir(parents=True)
    (file_link / ".m2" / "settings.xml").symlink_to(outside / "settings.xml")
    assert write_maven_settings(file_link, proxy)
    assert not (file_link / ".m2" / "settings.xml").is_symlink()

    folder_link = tmp_path / "b"
    folder_link.mkdir()
    (folder_link / ".m2").symlink_to(outside)
    assert not write_maven_settings(folder_link, proxy)

    home_link = tmp_path / "c"
    home_link.mkdir()
    (home_link / "home").symlink_to(outside)
    assert not write_maven_settings(home_link, proxy, home="home")

    assert (outside / "settings.xml").read_text(encoding="utf-8") == "mine"
    assert [p.name for p in outside.iterdir()] == ["settings.xml"]


def test_maven_opts_use_the_sandbox_home_tail_and_serial_downloads() -> None:
    assert maven_opts("/tmp/home") == "-Duser.home=/tmp/home"
    offline = maven_opts("/tmp/home", tail="/home/u/.m2/repository")
    assert "-Dmaven.repo.local.tail=/home/u/.m2/repository" in offline
    assert "threads=1" not in offline
    assert "-Daether.connector.basic.threads=1" in maven_opts("/cache/home", proxied=True)


def test_maven_env_keeps_the_projects_own_options() -> None:
    env = {"HOME": "/tmp/home", "MAVEN_OPTS": "-Xmx512m"}
    apply_maven_env(env)
    assert env["MAVEN_OPTS"] == "-Duser.home=/tmp/home -Xmx512m"
    untouched: dict[str, str] = {}
    apply_maven_env(untouched)
    assert untouched == {}


def test_host_maven_repository_is_found_only_when_present(tmp_path: Path) -> None:
    assert host_maven_repository(tmp_path) is None
    (tmp_path / ".m2" / "repository").mkdir(parents=True)
    assert host_maven_repository(tmp_path) == str((tmp_path / ".m2" / "repository").resolve())


async def test_bwrap_offers_only_the_maven_artifact_cache_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import patch

    from agent_forge.sandbox.bwrap import BwrapSandbox

    fake_home = tmp_path / "home"
    (fake_home / ".m2" / "repository").mkdir(parents=True)
    (fake_home / ".m2" / "settings.xml").write_text("<settings/>", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda _cls: fake_home))
    with (
        patch("agent_forge.sandbox.bwrap.platform.system", return_value="Linux"),
        patch("agent_forge.sandbox.bwrap.find_program", return_value="/usr/bin/bwrap"),
    ):
        sandbox = BwrapSandbox()
        await sandbox.start(str(repo), SandboxConfig(backend="bwrap", network_mode="off"))
        argv = sandbox._build_bwrap_argv("mvn -q test", seccomp_fd=9)
        env_vars = sandbox._build_env_vars()
        closed = BwrapSandbox()
        await closed.start(str(repo), SandboxConfig(backend="bwrap", mount_host_toolchains=False))
        closed_env = closed._build_env_vars()

    cache = str((fake_home / ".m2" / "repository").resolve())
    ro_binds = [argv[i + 1] for i, tok in enumerate(argv) if tok == "--ro-bind"]
    binds = [argv[i + 1] for i, tok in enumerate(argv) if tok == "--bind"]
    assert cache in ro_binds
    assert cache not in binds
    assert str((fake_home / ".m2").resolve()) not in ro_binds + binds
    # The sandbox home shows the host cache, so Maven needs no tail: Quarkus ignores it.
    assert "maven.repo.local.tail" not in env_vars["MAVEN_OPTS"]
    assert "-Duser.home=/tmp/home" in env_vars["MAVEN_OPTS"]
    assert "threads=1" not in env_vars["MAVEN_OPTS"]
    assert closed_env["MAVEN_OPTS"] == "-Duser.home=/tmp/home"


def test_offline_worker_is_told_how_the_user_opens_registries() -> None:
    from agent_forge.orchestration.super_agent_work import _worker_scope

    offline = _worker_scope(is_read_only=False, is_investigation=False, thread_network="off")
    online = _worker_scope(is_read_only=False, is_investigation=False, thread_network="registries")
    research = _worker_scope(is_read_only=True, is_investigation=False, thread_network="off")
    assert "Package registries only" in offline
    assert "Package registries only" not in online
    assert "Package registries only" not in research
