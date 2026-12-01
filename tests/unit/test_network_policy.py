"""Sandbox network modes and the egress policies they enforce (RFC-008 phase 1)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from agent_forge.agent.prompts import build_system_prompt
from agent_forge.config import SandboxSettings
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.sandbox.egress_proxy import EgressProxyServer
from agent_forge.sandbox.network_policy import (
    REGISTRY_HOSTS,
    describe_egress,
    detect_ecosystems,
    effective_network_mode,
    registry_domains,
    resolve_egress_policy,
)

if TYPE_CHECKING:
    from pathlib import Path


def _policy(tmp_path: Path, mode: str, *, domains: list[str] | None = None, net: bool = False):
    return resolve_egress_policy(
        mode, network_enabled=net, allowed_egress_domains=domains or [], repo_path=tmp_path
    )


class TestModes:
    def test_detects_ecosystems_from_root_markers(self, tmp_path: Path) -> None:
        assert detect_ecosystems(tmp_path) == ()
        (tmp_path / "requirements-dev.txt").write_text("sqlalchemy\n")
        (tmp_path / "package.json").write_text("{}")
        assert detect_ecosystems(tmp_path) == ("python", "node")

    def test_registries_follow_ecosystems_or_fall_back_to_all(self) -> None:
        assert registry_domains(("go",)) == ("proxy.golang.org", "sum.golang.org")
        every = registry_domains(())
        assert set(every) == {h for hosts in REGISTRY_HOSTS.values() for h in hosts}

    def test_registry_sets_leave_out_upload_hosts(self) -> None:
        every = registry_domains(())
        assert "upload.pypi.org" not in every
        assert "crates.io" not in every

    def test_effective_mode_prefers_explicit_then_legacy_fields(self) -> None:
        mode = effective_network_mode
        assert mode("open", network_enabled=False, allowed_egress_domains=["x.org"]) == "open"
        assert mode("", network_enabled=True, allowed_egress_domains=["x.org"]) == "allowlist"
        assert mode("", network_enabled=True, allowed_egress_domains=[]) == "legacy-open"
        assert mode("", network_enabled=False, allowed_egress_domains=[]) == "off"
        with pytest.raises(ValueError, match="Unknown sandbox network mode"):
            mode("lan", network_enabled=False, allowed_egress_domains=[])

    def test_policies_per_mode(self, tmp_path: Path) -> None:
        (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
        assert _policy(tmp_path, "off", net=True) is None
        assert _policy(tmp_path, "", net=True) is None

        registries = _policy(tmp_path, "registries")
        assert registries is not None
        assert registries.domains == ("pypi.org", "files.pythonhosted.org")
        assert registries.http_methods == frozenset({"GET", "HEAD"})
        assert registries.ports == frozenset({80, 443})

        allow = _policy(tmp_path, "allowlist", domains=["api.github.com"])
        assert allow is not None
        assert allow.domains == ("pypi.org", "files.pythonhosted.org", "api.github.com")

        legacy = _policy(tmp_path, "", domains=["api.github.com"])
        assert legacy is not None
        assert legacy.domains == ("api.github.com",)

        open_policy = _policy(tmp_path, "open")
        assert open_policy is not None
        assert open_policy.allow_any_public
        assert open_policy.ports == frozenset()

    def test_settings_validate_mode(self) -> None:
        assert SandboxSettings(network_mode="Registries").network_mode == "registries"
        with pytest.raises(ValueError, match="Unknown sandbox network mode"):
            SandboxSettings(network_mode="everything")

    def test_prompt_names_the_mode_and_hosts(self, tmp_path: Path) -> None:
        cfg = SandboxConfig(network_mode="registries")
        egress = describe_egress(cfg, tmp_path)
        assert egress.startswith("registries: ")
        prompt = build_system_prompt("task", [], network_egress=egress)
        assert "enforced egress proxy" in prompt
        assert "pypi.org" in prompt
        assert "Do NOT attempt to access the internet" not in prompt
        assert describe_egress(SandboxConfig(), tmp_path) == ""


async def _proxy_status(proxy: EgressProxyServer, request: bytes) -> bytes:
    assert proxy.bound_port is not None
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.bound_port)
    writer.write(request)
    await writer.drain()
    line = await reader.readline()
    writer.close()
    return line


class TestProxyPolicy:
    @pytest.mark.asyncio
    async def test_ports_methods_and_any_public(self) -> None:
        dialed: list[tuple[str, int]] = []

        async def connector(host: str, port: int):
            dialed.append((host, port))
            raise OSError("no upstream in unit tests")

        proxy = EgressProxyServer(
            ["pypi.org"],
            connector=connector,
            allowed_ports=[80, 443],
            http_methods=["GET", "HEAD"],
        )
        await proxy.start()
        try:
            denied_port = await _proxy_status(
                proxy, b"CONNECT pypi.org:22 HTTP/1.1\r\nHost: pypi.org:22\r\n\r\n"
            )
            assert b" 403 " in denied_port
            denied_method = await _proxy_status(
                proxy, b"POST http://pypi.org/x HTTP/1.1\r\nHost: pypi.org\r\n\r\n"
            )
            assert b" 403 " in denied_method
            allowed = await _proxy_status(
                proxy, b"GET http://pypi.org/simple/ HTTP/1.1\r\nHost: pypi.org\r\n\r\n"
            )
            assert b" 502 " in allowed  # policy allowed it; the fake upstream failed
            assert dialed == [("pypi.org", 80)]

            proxy.update_policy([], allow_any_public=True)
            any_host = await _proxy_status(
                proxy, b"CONNECT example.com:8443 HTTP/1.1\r\nHost: example.com\r\n\r\n"
            )
            assert b" 502 " in any_host
            ip_literal = await _proxy_status(
                proxy, b"CONNECT 1.1.1.1:443 HTTP/1.1\r\nHost: 1.1.1.1\r\n\r\n"
            )
            assert b" 403 " in ip_literal or b" 400 " in ip_literal
        finally:
            await proxy.stop()

    def test_empty_policy_needs_any_public(self) -> None:
        with pytest.raises(ValueError, match="at least one allowed domain"):
            EgressProxyServer([])
        EgressProxyServer([], allow_any_public=True)


def _docker_client() -> MagicMock:
    network = MagicMock()
    network.name = "agent-forge-egress-test"
    network.attrs = {"IPAM": {"Config": [{"Gateway": "127.0.0.1"}]}}
    container = MagicMock(id="c1", short_id="c1")
    client = MagicMock()
    client.containers.run.return_value = container
    client.networks.create.return_value = network
    return client


class TestBackends:
    @pytest.mark.asyncio
    async def test_docker_runs_registries_mode_on_internal_network(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module x\n")
        client = _docker_client()
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(
                str(tmp_path), SandboxConfig(network_mode="registries", writable_cache_mounts=True)
            )
            try:
                kwargs = client.containers.run.call_args.kwargs
                assert kwargs["network"] == "agent-forge-egress-test"
                assert "/cache" in kwargs["tmpfs"]
                policy = sandbox.egress_policy
                assert policy is not None
                assert policy.domains == ("proxy.golang.org", "sum.golang.org")
            finally:
                await sandbox.stop()

    @pytest.mark.asyncio
    async def test_docker_explicit_off_wins_over_network_enabled(self, tmp_path: Path) -> None:
        client = _docker_client()
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(
                str(tmp_path), SandboxConfig(network_mode="off", network_enabled=True)
            )
            try:
                kwargs = client.containers.run.call_args.kwargs
                assert kwargs["network_mode"] == "none"
                client.networks.create.assert_not_called()
            finally:
                await sandbox.stop()

    @pytest.mark.asyncio
    async def test_bwrap_refuses_proxied_modes(self, tmp_path: Path) -> None:
        with (
            patch("agent_forge.sandbox.bwrap.platform.system", return_value="Linux"),
            patch("agent_forge.sandbox.bwrap.shutil.which", return_value="/usr/bin/bwrap"),
        ):
            for mode in ("registries", "allowlist", "open"):
                with pytest.raises(SandboxStartupError, match="cannot enforce"):
                    await BwrapSandbox().start(
                        str(tmp_path), SandboxConfig(backend="bwrap", network_mode=mode)
                    )
