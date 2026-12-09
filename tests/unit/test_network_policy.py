"""Sandbox network modes and the egress policies they enforce (RFC-008 phase 1)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from agent_forge.agent.prompts import build_system_prompt
from agent_forge.config import SandboxSettings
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
        assert "The sandbox network is off" not in prompt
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
    async def test_bwrap_serves_proxied_modes_inside_its_namespace(self, tmp_path: Path) -> None:
        """Every mode runs through the proxy; the host network is never shared (#477)."""
        (tmp_path / "requirements.txt").write_text("requests\n", encoding="utf-8")
        with (
            patch("agent_forge.sandbox.bwrap.platform.system", return_value="Linux"),
            patch("agent_forge.sandbox.bwrap.shutil.which", return_value="/usr/bin/bwrap"),
        ):
            for mode, expected in (("registries", "registries"), ("open", "open")):
                sandbox = BwrapSandbox()
                await sandbox.start(
                    str(tmp_path), SandboxConfig(backend="bwrap", network_mode=mode)
                )
                try:
                    assert sandbox.network_mode == expected
                    argv = sandbox._build_bwrap_argv("true", seccomp_fd=9)
                    assert "--net" in argv  # joins the sandbox namespace
                    joined = " ".join(argv)
                    assert "HTTPS_PROXY" in joined
                    assert "http://af:" in joined and "@127.0.0.1:" in joined
                finally:
                    await sandbox.stop()

    @pytest.mark.asyncio
    async def test_bwrap_legacy_network_becomes_proxied_open(self, tmp_path: Path) -> None:
        with (
            patch("agent_forge.sandbox.bwrap.platform.system", return_value="Linux"),
            patch("agent_forge.sandbox.bwrap.shutil.which", return_value="/usr/bin/bwrap"),
        ):
            sandbox = BwrapSandbox()
            await sandbox.start(str(tmp_path), SandboxConfig(backend="bwrap", network_enabled=True))
            try:
                assert sandbox.network_mode == "open"
                assert sandbox.supports_network_modes
                await sandbox.set_network_mode("off")
                assert sandbox.network_mode == "off"
                argv = sandbox._build_bwrap_argv("true", seccomp_fd=9)
                assert "HTTPS_PROXY" not in " ".join(argv)
            finally:
                await sandbox.stop()


class _FakeModesSandbox:
    supports_network_modes = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    async def set_network_mode(self, mode: str, *, extra_domains: list[str]):
        from agent_forge.sandbox.network_policy import EgressPolicy

        self.calls.append((mode, list(extra_domains)))
        if mode == "off":
            return None
        return EgressPolicy(mode=mode, domains=("pypi.org",))


class TestRequestSandboxPermission:
    @pytest.mark.asyncio
    async def test_gate_always_asks_even_in_auto_mode(self) -> None:
        from agent_forge.agent.approvals import ApprovalGate
        from agent_forge.tools.sandbox_permission import RequestSandboxPermissionTool

        tool = RequestSandboxPermissionTool()
        args = {"mode": "registries", "reason": "Install SQLAlchemy to start the app."}
        asked: list[str] = []

        async def approver(request) -> bool:
            asked.append(request.category)
            return False

        request, decision = await ApprovalGate("auto", approver).evaluate(
            tool.name, args, tool=tool
        )
        assert request is not None and decision is not None
        assert asked == ["sandbox_network_registries"]
        assert not decision.approved
        assert "package downloads" in request.reason

        _, unattended = await ApprovalGate("auto").evaluate(tool.name, args, tool=tool)
        assert unattended is not None and not unattended.approved

    def test_only_registries_can_be_granted_for_the_session(self) -> None:
        from agent_forge.acp.server_state import _permission_options
        from agent_forge.agent.approvals import classify_destructive_tool_call
        from agent_forge.tools.sandbox_permission import RequestSandboxPermissionTool

        tool = RequestSandboxPermissionTool()

        def option_ids(mode: str) -> list[str]:
            request = classify_destructive_tool_call(
                tool.name, {"mode": mode, "reason": "r", "hosts": ["api.github.com"]}, tool=tool
            )
            assert request is not None
            return [o["optionId"] for o in _permission_options(request)]

        assert "allow_always" in option_ids("registries")
        assert "allow_always" not in option_ids("allowlist")
        assert "allow_always" not in option_ids("open")

    @pytest.mark.asyncio
    async def test_execute_switches_mode_and_validates(self) -> None:
        from agent_forge.tools.sandbox_permission import RequestSandboxPermissionTool

        tool = RequestSandboxPermissionTool()
        sandbox = _FakeModesSandbox()
        ok = await tool.execute({"mode": "registries", "reason": "r"}, sandbox)  # type: ignore[arg-type]
        assert ok.exit_code == 0 and "registries" in ok.output
        bad = await tool.execute({"mode": "allowlist", "reason": "r"}, sandbox)  # type: ignore[arg-type]
        assert bad.exit_code == 1
        bad_host = await tool.execute(
            {"mode": "allowlist", "hosts": ["127.0.0.1"], "reason": "r"},
            sandbox,  # type: ignore[arg-type]
        )
        assert bad_host.exit_code == 1
        assert sandbox.calls == [("registries", [])]

        unsupported = await tool.execute({"mode": "open", "reason": "r"}, object())  # type: ignore[arg-type]
        assert unsupported.exit_code == 1 and "Docker" in unsupported.error

    @pytest.mark.asyncio
    async def test_local_servers_always_asks_and_flips_the_sandbox(self) -> None:
        """#500: no access level allows listening on macOS without the user."""
        from agent_forge.agent.approvals import ApprovalGate
        from agent_forge.agent.permission_levels import decide_by_level
        from agent_forge.tools.sandbox_permission import (
            LOCAL_SERVERS_CATEGORY,
            RequestSandboxPermissionTool,
        )

        tool = RequestSandboxPermissionTool()
        args = {"mode": "local_servers", "reason": "Start the dev server for the preview."}
        assert tool.approval_category_for(args) == LOCAL_SERVERS_CATEGORY
        assert "reached from your network" in tool.approval_summary(args)
        for level in ("review", "boundary", "auto", "full"):
            assert decide_by_level(level, LOCAL_SERVERS_CATEGORY, None) is None
        _, unattended = await ApprovalGate("auto").evaluate(tool.name, args, tool=tool)
        assert unattended is not None and not unattended.approved

        class _Seatbelt:
            allowed = False

            def allow_local_servers(self) -> None:
                self.allowed = True

        mac = _Seatbelt()
        ok = await tool.execute(args, mac)  # type: ignore[arg-type]
        assert ok.exit_code == 0 and mac.allowed
        other = await tool.execute(args, object())  # type: ignore[arg-type]
        assert other.exit_code == 0 and "already listen" in other.output


class TestLiveSwitch:
    @pytest.mark.asyncio
    async def test_docker_switches_off_to_registries_and_back(self, tmp_path: Path) -> None:
        (tmp_path / "requirements.txt").write_text("sqlalchemy\n")
        client = _docker_client()
        none_network = MagicMock()
        client.networks.get.return_value = none_network
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(str(tmp_path), SandboxConfig())
            try:
                assert sandbox.network_mode == "off"
                assert client.containers.run.call_args.kwargs["network_mode"] == "none"
                policy = await sandbox.set_network_mode("registries")
                assert policy is not None and "pypi.org" in policy.domains
                network = client.networks.create.return_value
                none_network.disconnect.assert_called_once()
                network.connect.assert_called_once()
                assert sandbox.network_mode == "registries"
                assert "HTTPS_PROXY" in sandbox._exec_env

                widened = await sandbox.set_network_mode("allowlist", extra_domains=["x.org"])
                assert widened is not None and "x.org" in widened.domains
                client.networks.create.assert_called_once()  # proxy updated in place

                assert await sandbox.set_network_mode("off") is None
                network.disconnect.assert_called_once()
                assert sandbox.network_mode == "off"
                assert sandbox._exec_env == {}
            finally:
                await sandbox.stop()

    @pytest.mark.asyncio
    async def test_legacy_open_sandbox_refuses_live_switch(self, tmp_path: Path) -> None:
        client = _docker_client()
        with patch("agent_forge.sandbox.docker.docker") as mock_docker:
            mock_docker.from_env.return_value = client
            sandbox = DockerSandbox()
            await sandbox.start(str(tmp_path), SandboxConfig(network_enabled=True))
            try:
                with pytest.raises(ValueError, match="open bridge network"):
                    await sandbox.set_network_mode("registries")
            finally:
                await sandbox.stop()
