"""Unit-test fixtures: keep bubblewrap sandboxes off the real kernel.

Unit tests do not need ``bwrap`` installed. The namespace holder, ``nsenter``
and resource-limit probes are replaced with fakes; the integration suite
(``tests/integration/test_bwrap_sandbox_integration.py``) runs the real ones.
"""

from __future__ import annotations

import socket
from typing import ClassVar

import pytest


class FakeNamespaceHolder:
    """Stands in for :class:`agent_forge.sandbox.bwrap_netns.NamespaceHolder`."""

    instances: ClassVar[list[FakeNamespaceHolder]] = []

    def __init__(self, bwrap_path: str) -> None:
        self.bwrap_path = bwrap_path
        self.started = False
        self.stopped = False
        self.connected: list[int] = []
        FakeNamespaceHolder.instances.append(self)

    @property
    def pid(self) -> int:
        return 4242

    @property
    def running(self) -> bool:
        return self.started and not self.stopped

    def nsenter_prefix(self, nsenter_path: str) -> list[str]:
        return [nsenter_path, "--target=4242", "--user", "--net", "--preserve-credentials", "--"]

    async def start(self) -> None:
        self.started = True

    async def listen(self) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(8)
        sock.setblocking(False)
        return sock

    async def connect(self, port: int) -> socket.socket:
        self.connected.append(port)
        sock = socket.create_connection(("127.0.0.1", port))
        sock.setblocking(False)
        return sock

    async def stop(self) -> None:
        self.stopped = True


@pytest.fixture(autouse=True)
def _fake_bwrap_namespaces(monkeypatch: pytest.MonkeyPatch) -> type[FakeNamespaceHolder]:
    FakeNamespaceHolder.instances = []
    monkeypatch.setattr("agent_forge.sandbox.bwrap.NamespaceHolder", FakeNamespaceHolder)
    monkeypatch.setattr("agent_forge.sandbox.bwrap.nsenter_path", lambda: "/usr/bin/nsenter")
    monkeypatch.setattr("agent_forge.sandbox.bwrap.limit_prefix", lambda **_: [])
    monkeypatch.setattr("agent_forge.sandbox.bwrap.launch_env", dict)
    return FakeNamespaceHolder
