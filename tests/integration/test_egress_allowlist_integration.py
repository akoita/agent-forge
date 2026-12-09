"""The egress allowlist holds against bypass attempts on a real Docker sandbox (RFC-008 phase 0)."""

from __future__ import annotations

import os
import textwrap
from typing import TYPE_CHECKING

import pytest

from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sandbox.docker import DockerSandbox

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.integration

_DOCKER_IMAGE = os.environ.get("AGENT_FORGE_SANDBOX_IMAGE", "agent-forge-sandbox:latest")

# Each probe prints one "name=result" line. It runs inside the sandbox with the
# proxy variables the sandbox received, so it sees what an agent command sees.
_PROBE = textwrap.dedent(
    """
    import os, socket, urllib.request, urllib.error

    def direct(host, port):
        s = socket.socket()
        s.settimeout(4)
        try:
            s.connect((host, port))
            return "connected"
        except OSError as exc:
            return f"blocked:{exc.errno}"
        finally:
            s.close()

    def via_proxy(url):
        try:
            return str(urllib.request.urlopen(url, timeout=8).status)
        except urllib.error.HTTPError as exc:
            return str(exc.code)
        except Exception as exc:
            return f"error:{type(exc).__name__}"

    def no_proxy(url):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            return str(opener.open(url, timeout=4).status)
        except Exception as exc:
            return f"blocked:{type(exc).__name__}"

    print("proxy_set=" + str(bool(os.environ.get("HTTPS_PROXY"))))
    print("direct_public=" + direct("1.1.1.1", 443))
    print("direct_metadata=" + direct("169.254.169.254", 80))
    print("noproxy_http=" + no_proxy("http://example.com/"))
    print("proxy_denied=" + via_proxy("http://example.com/"))
    print("proxy_metadata=" + via_proxy("http://169.254.169.254/latest/meta-data/"))
    print("proxy_allowed=" + via_proxy("http://pypi.org/simple/"))
    """
)


def _require_docker() -> None:
    try:
        import docker

        docker.from_env().images.get(_DOCKER_IMAGE)
    except Exception:  # noqa: BLE001 - any Docker problem means "skip"
        pytest.skip(f"Docker daemon or {_DOCKER_IMAGE} image unavailable")


def _parse(stdout: str) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in stdout.splitlines() if "=" in line)
    return {key: value for key, value in pairs}


@pytest.mark.asyncio
@pytest.mark.parametrize("network_enabled", [False, True])
async def test_allowlisted_sandbox_cannot_bypass_the_proxy(
    tmp_path: Path, network_enabled: bool
) -> None:
    _require_docker()
    (tmp_path / "probe.py").write_text(_PROBE)
    sandbox = DockerSandbox()
    await sandbox.start(
        str(tmp_path),
        SandboxConfig(
            image=_DOCKER_IMAGE,
            network_enabled=network_enabled,
            allowed_egress_domains=["pypi.org"],
            timeout_seconds=60,
        ),
    )
    try:
        result = await sandbox.exec("python3 /workspace/probe.py", timeout_seconds=60)
        proxy = sandbox._egress_proxy
        assert proxy is not None
        allowed, blocked = proxy.allowed_requests, proxy.blocked_requests
    finally:
        await sandbox.stop()

    out = _parse(result.stdout)
    assert out["proxy_set"] == "True", result
    # No route out except the proxy, whatever network_enabled says.
    assert out["direct_public"].startswith("blocked"), out
    assert out["direct_metadata"].startswith("blocked"), out
    assert out["noproxy_http"].startswith("blocked"), out
    # The proxy refuses hosts outside the list and the metadata address.
    assert out["proxy_denied"] == "403", out
    assert out["proxy_metadata"] == "403", out
    # The proxy lets the listed host through. The status depends on the host's own
    # network (an upstream firewall may answer), so check the proxy's decision.
    assert "pypi.org" in allowed, out
    assert "pypi.org" not in blocked, out
    assert "example.com" in blocked


@pytest.mark.asyncio
async def test_egress_network_is_removed_on_stop(tmp_path: Path) -> None:
    _require_docker()
    import docker

    client = docker.from_env()
    sandbox = DockerSandbox()
    await sandbox.start(
        str(tmp_path),
        SandboxConfig(image=_DOCKER_IMAGE, allowed_egress_domains=["pypi.org"]),
    )
    network = sandbox._egress_network
    assert network is not None
    name = network.name
    assert client.networks.get(name).attrs["Internal"] is True
    await sandbox.stop()
    assert not client.networks.list(names=[name])


_MODE_PROBE = textwrap.dedent(
    """
    import socket, urllib.request, urllib.error

    def via_proxy(url, method="GET"):
        req = urllib.request.Request(url, method=method, data=b"x" if method == "POST" else None)
        try:
            return str(urllib.request.urlopen(req, timeout=8).status)
        except urllib.error.HTTPError as exc:
            return str(exc.code)
        except Exception as exc:
            return f"error:{type(exc).__name__}"

    s = socket.socket()
    s.settimeout(4)
    try:
        s.connect(("1.1.1.1", 443))
        print("direct_public=connected")
    except OSError as exc:
        print(f"direct_public=blocked:{exc.errno}")
    print("other_host=" + via_proxy("http://example.com/"))
    print("registry_post=" + via_proxy("http://pypi.org/legacy/", "POST"))
    print("metadata=" + via_proxy("http://169.254.169.254/latest/meta-data/"))
    print("registry_get=" + via_proxy("http://pypi.org/simple/"))
    """
)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["registries", "open"])
async def test_network_modes_are_enforced(tmp_path: Path, mode: str) -> None:
    _require_docker()
    (tmp_path / "requirements.txt").write_text("sqlalchemy\n")
    (tmp_path / "probe.py").write_text(_MODE_PROBE)
    sandbox = DockerSandbox()
    await sandbox.start(
        str(tmp_path),
        SandboxConfig(image=_DOCKER_IMAGE, network_mode=mode, timeout_seconds=60),
    )
    try:
        result = await sandbox.exec("python3 /workspace/probe.py", timeout_seconds=60)
        proxy = sandbox._egress_proxy
        assert proxy is not None
        allowed, blocked = proxy.allowed_requests, proxy.blocked_requests
    finally:
        await sandbox.stop()

    out = _parse(result.stdout)
    assert out["direct_public"].startswith("blocked"), out
    assert out["metadata"] == "403", out
    assert "pypi.org" in allowed, out
    if mode == "registries":
        assert out["other_host"] == "403", out
        assert out["registry_post"] == "403", out
        assert "example.com" in blocked
    else:
        # Allowed by policy; whether the upstream answers depends on the host network.
        assert out["other_host"] != "403", out
        assert "example.com" not in blocked, out


@pytest.mark.asyncio
async def test_live_switch_from_off_to_registries_and_back(tmp_path: Path) -> None:
    _require_docker()
    (tmp_path / "requirements.txt").write_text("sqlalchemy\n")
    (tmp_path / "probe.py").write_text(_MODE_PROBE)
    sandbox = DockerSandbox()
    await sandbox.start(str(tmp_path), SandboxConfig(image=_DOCKER_IMAGE, timeout_seconds=60))
    try:
        before = _parse(
            (await sandbox.exec("python3 /workspace/probe.py", timeout_seconds=60)).stdout
        )
        if sandbox.describe().get("runtime", "").startswith("runsc"):
            # gVisor cannot join a network after start: the switch fails loudly and
            # the sandbox stays offline (#295).
            with pytest.raises(ValueError, match="gVisor"):
                await sandbox.set_network_mode("registries")
            still_off = _parse(
                (await sandbox.exec("python3 /workspace/probe.py", timeout_seconds=60)).stdout
            )
            assert still_off["direct_public"].startswith("blocked"), still_off
            assert still_off["registry_get"].startswith("error"), still_off
            assert sandbox._egress_proxy is None
            return
        policy = await sandbox.set_network_mode("registries")
        assert policy is not None
        during = _parse(
            (await sandbox.exec("python3 /workspace/probe.py", timeout_seconds=60)).stdout
        )
        proxy = sandbox._egress_proxy
        assert proxy is not None
        allowed = proxy.allowed_requests
        await sandbox.set_network_mode("off")
        after = _parse(
            (await sandbox.exec("python3 /workspace/probe.py", timeout_seconds=60)).stdout
        )
    finally:
        await sandbox.stop()

    # Off: no proxy and no route, so even the registry fails without a 403.
    assert before["direct_public"].startswith("blocked"), before
    assert before["registry_get"].startswith("error"), before
    # Registries: the proxy is the only exit and applies the policy.
    assert during["direct_public"].startswith("blocked"), during
    assert during["other_host"] == "403", during
    assert during["metadata"] == "403", during
    assert "pypi.org" in allowed, during
    # Off again: the network is gone.
    assert after["direct_public"].startswith("blocked"), after
    assert after["registry_get"].startswith("error"), after
